// Signatures and private keys stay sealed for storage and delivery.
import {api, session} from "./ui.js";

const encode = text => new TextEncoder().encode(text);
const decode = bytes => new TextDecoder("utf-8", {fatal:true}).decode(bytes);
const random = n => crypto.getRandomValues(new Uint8Array(n));
const from64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
function base64(bytes) {
    const data = new Uint8Array(bytes);
    let out = "";
    for (let i=0; i<data.length; i+=8192) out += String.fromCharCode(...data.subarray(i, i+8192));
    return btoa(out);
}

const rsa = {name:"RSA-OAEP", hash:"SHA-256"};
const aes = {name:"AES-GCM", length:256};
const gcm = (iv, context) => ({name:"AES-GCM", iv, additionalData:encode(context), tagLength:128});
const vaultAAD = (account, revision) => JSON.stringify(["texgroup/profile/1",account,revision]);
const rowAAD = (binding, account) => JSON.stringify(["texgroup/consent/1",binding,account]);

function available() {
    if (!window.isSecureContext || !crypto.subtle) throw Error("Откройте портал по HTTPS для работы с подписью.");
}
async function derive(pass, salt) {
    available();
    const phrase = await crypto.subtle.importKey("raw",encode(pass),"PBKDF2",false,["deriveKey"]);
    return crypto.subtle.deriveKey({name:"PBKDF2",hash:"SHA-256",salt,iterations:600000},
        phrase, aes, false, ["encrypt","decrypt"]);
}
export async function unlock(pass, documentId="") {
    available();
    const path="/api/v1/forms/vault"+(documentId?"?document="+encodeURIComponent(documentId):"");
    const v = await api(path);
    if (!v.revision) throw Error("Настройте подпись в разделе «Мои данные».");
    if (v.account !== session.me.id) throw Error("Аккаунт изменился.");
    try {
        const key = await derive(pass,from64(v.salt));
        const raw = await crypto.subtle.decrypt(gcm(from64(v.iv),vaultAAD(v.account,v.revision)),key,from64(v.data));
        return {...JSON.parse(decode(raw)), account:v.account, revision:v.revision, public:v.public};
    } catch {
        throw Error("Проверьте парольную фразу. Профиль не удалось открыть.");
    }
}
async function protectProfile(profile, pass, signature, initialRevision=0) {
    available();
    if (pass.length < 12) throw Error("Нужно не менее 12 символов в парольной фразе.");
    const account = session.me.id;
    if (profile && profile.account !== account) throw Error("Аккаунт изменился.");
    if (!profile) {
        const keys = await crypto.subtle.generateKey({...rsa, modulusLength:2048,
            publicExponent:new Uint8Array([1,0,1])},true,["encrypt","decrypt"]);
        profile = {revision:initialRevision, public:base64(await crypto.subtle.exportKey("spki",keys.publicKey)),
            private:base64(await crypto.subtle.exportKey("pkcs8",keys.privateKey))};
    }
    const iv = random(12), salt = random(16);
    const key = await derive(pass,salt);
    // Retain the old encrypted fields until the owner explicitly imports them.
    const legacy = profile.values && Object.keys(profile.values).length;
    const payload = {signature,private:profile.private};
    if (legacy) payload.values=profile.values;
    const raw = encode(JSON.stringify(payload));
    const data = await crypto.subtle.encrypt(gcm(iv,vaultAAD(account,profile.revision+1)),key,raw);
    if (data.byteLength > 270000) throw Error("Уменьшите изображение подписи или длину полей.");
    if (account !== session.me?.id) throw Error("Аккаунт изменился.");
    return {layout:legacy?1:2,public:profile.public,revision:profile.revision,
        iv:base64(iv),salt:base64(salt),data:base64(data)};
}
export async function saveProfile(profile, pass, signature) {
    const body=await protectProfile(profile, pass, signature);
    await api("/api/v1/forms/vault",{method:"POST",body});
}
export async function resetProfile(info, pass, signature) {
    if (info.account!==session.me?.id) throw Error("Аккаунт изменился.");
    const vault=await protectProfile(null,pass,signature,info.revision);
    await api("/api/v1/forms/vault/reset",{method:"POST",body:{vault,stamp:info.stamp,confirmed:true}});
}
export async function prepareMigration(pass) {
    const old=await unlock(pass);
    if (!old.values) throw Error("Профиль уже обновлён. Откройте анкету заново.");
    const {values,...signatureProfile}=old;
    const vault=await protectProfile(signatureProfile,pass,old.signature);
    return {account:old.account,values,vault};
}

// Move only the transparent margins. Keep the scale, colours and antialiased strokes.
function centerInk(context) {
    const {width, height} = context.canvas;
    const pixels = context.getImageData(0, 0, width, height);
    let left = width, right = -1, top = height, bottom = -1;
    for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
            if (pixels.data[(y * width + x) * 4 + 3] === 0) continue;
            left = Math.min(left, x);
            right = Math.max(right, x);
            top = Math.min(top, y);
            bottom = y;
        }
    }
    const dx = Math.round((width - 1 - right - left) / 2);
    const dy = Math.round((height - 1 - bottom - top) / 2);
    if (dx || dy) {
        context.clearRect(0, 0, width, height);
        context.putImageData(pixels, dx, dy);
    }
}

export async function signatureImage(file) {
    if (file.size > 4*1024*1024 || !["image/png","image/jpeg"].includes(file.type)) throw Error("Выберите PNG или JPEG до 4 МиБ.");
    const bitmap = await createImageBitmap(file);
    const canvas = document.createElement("canvas");
    canvas.width=540;
    canvas.height=180;
    const scale = Math.min(540/bitmap.width,180/bitmap.height);
    const w = bitmap.width*scale, h = bitmap.height*scale;
    const context = canvas.getContext("2d", {alpha:true});
    context.drawImage(bitmap,(540-w)/2,(180-h)/2,w,h);
    bitmap.close();
    centerInk(context);
    const png = canvas.toDataURL("image/png").split(",")[1];
    if (png.length > 244000) throw Error("Обрежьте фотографию до подписи на однотонном фоне.");
    return png;
}

// Normalize earlier uploads for both preview and export. Re-encode untrusted
// participant images locally before embedding them in the author's document.
export async function documentSignature(image) {
    if (!image?.startsWith("iVBORw0KGgo")) throw Error("Некорректная подпись.");
    return signatureImage(new Blob([from64(image)], {type:"image/png"}));
}
export function contribution(doc, profile) {
    return Object.fromEntries(doc.required.map(key => [key, key === "signature" ? profile.signature : profile.values[key] || ""]));
}
export async function seal(doc, profile) {
    const subset = contribution(doc,profile);
    if (doc.required.includes("signature") && !subset.signature) throw Error("Загрузите подпись в «Мои данные».");
    const recipient = await crypto.subtle.importKey("spki",from64(doc.public),rsa,false,["encrypt"]);
    const key = await crypto.subtle.generateKey(aes,true,["encrypt"]);
    const iv = random(12);
    const data = await crypto.subtle.encrypt(gcm(iv,rowAAD(doc.binding,profile.account)),key,encode(JSON.stringify(subset)));
    const wrapped = await crypto.subtle.encrypt(rsa,recipient,await crypto.subtle.exportKey("raw",key));
    if (profile.account !== session.me?.id) throw Error("Аккаунт изменился.");
    return {binding:doc.binding,choice:"approve",iv:base64(iv),key:base64(wrapped),data:base64(data)};
}
async function openRows(response, profile) {
    if (!response.rows.length) return [];
    if (response.bio_only) return response.rows.map(row=>row.values);
    const recipient = await crypto.subtle.importKey("pkcs8",from64(profile.private),rsa,false,["decrypt"]);
    return Promise.all(response.rows.map(async row => {
        const raw = await crypto.subtle.decrypt(rsa,recipient,from64(row.key));
        const key = await crypto.subtle.importKey("raw",raw,aes,false,["decrypt"]);
        const data = await crypto.subtle.decrypt(gcm(from64(row.iv),rowAAD(response.binding,row.account)),key,from64(row.data));
        return JSON.parse(decode(data));
    }));
}

// Word accepts uncompressed ZIP entries. Only fixed part names supplied by the renderer are written.
function zip(parts) {
    const files = [], directory = [];
    let offset=0, size=0;
    for (const [filename, bytes] of Object.entries(parts)) {
        const name = encode(filename);
        let crc = 0xffffffff;
        for (const byte of bytes) {
            crc ^= byte;
            for (let bit=0; bit<8; bit++) crc = (crc>>>1) ^ ((crc & 1) ? 0xedb88320 : 0);
        }
        const local = new DataView(new ArrayBuffer(30));
        local.setUint32(0,0x04034b50,true);
        local.setUint16(4,20,true);
        local.setUint16(12,33,true);
        local.setUint32(14,~crc,true);
        local.setUint32(18,bytes.length,true);
        local.setUint32(22,bytes.length,true);
        local.setUint16(26,name.length,true);
        const entry = new DataView(new ArrayBuffer(46));
        entry.setUint32(0,0x02014b50,true);
        entry.setUint16(4,20,true);
        new Uint8Array(entry.buffer).set(new Uint8Array(local.buffer,4),6);
        entry.setUint32(42,offset,true);
        files.push(local.buffer,name,bytes);
        directory.push(entry.buffer,name);
        offset+=30+name.length+bytes.length;
        size+=46+name.length;
    }
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0,0x06054b50,true);
    end.setUint16(8,directory.length/2,true);
    end.setUint16(10,directory.length/2,true);
    end.setUint32(12,size,true);
    end.setUint32(16,offset,true);
    return new Blob([...files,...directory,end.buffer],{type:"application/vnd.openxmlformats-officedocument.wordprocessingml.document"});
}
export async function completedFile(result, profile) {
    const rows = await openRows(result,profile);
    const {parts,markers,images} = result.package;
    const files = Object.fromEntries(Object.entries(parts).map(([path,data])=>[path,from64(data)]));
    const path = "word/document.xml";
    const xml = new DOMParser().parseFromString(decode(files[path]),"application/xml");
    if (xml.querySelector("parsererror")) throw Error("Ошибка разметки Word.");
    for (const t of xml.getElementsByTagNameNS("http://schemas.openxmlformats.org/wordprocessingml/2006/main","t")) {
        t.textContent = t.textContent.replace(/__TG_[a-f0-9]{20}_\d+_[a-z][a-z0-9_]*?__/g, token => {
            if (!Object.hasOwn(markers,token)) return token;
            const [i,key] = markers[token];
            const value = rows[i][key];
            if (typeof value !== "string" || value.length > 500 || /[\x00-\x1f\u202a-\u202e]/.test(value))
                throw Error("Повреждено поле участника.");
            return value;
        });
    }
    files[path]=encode(new XMLSerializer().serializeToString(xml));
    for (const [name,index] of Object.entries(images)) {
        files[name]=from64(await documentSignature(rows[index].signature));
    }
    return zip(files);
}
