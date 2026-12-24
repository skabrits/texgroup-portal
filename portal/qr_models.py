"""Single-material equipment tags. All coordinates are in mm, print face up."""
from __future__ import annotations

import io
import math
import struct
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel, QRAlphaNum, QR8bitByte

from .db import require

# One 0.20 mm process. The holder stays below the inking plane.
BASE, HOLDER, TOP = 0.8, 1.0, 1.4
GAP, USABLE = 3.0, 222.0  # centred on a 256 mm A1 bed
PITCH = {"small": 0.80, "normal": 0.90, "large": 1.05}
LIMIT = 48


class Tag(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    item: str = Field(pattern="^[a-f0-9]{20}$")
    instance: str = Field(default="", pattern="^([a-f0-9]{20})?$")
    mount: Literal["tape", "eye", "clip"]
    diameter: float | None = Field(default=None, ge=2.5, le=12, allow_inf_nan=False)
    copies: int = Field(default=1, ge=1, le=LIMIT)

    @model_validator(mode="after")
    def size(self):
        if (self.mount == "clip") != (self.diameter is not None):
            raise ValueError("Укажите диаметр только для защёлки")
        return self


class Plate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tags: list[Tag] = Field(min_length=1, max_length=LIMIT)
    size: Literal["small", "normal", "large"] = "normal"
    link: bool = False

    @model_validator(mode="after")
    def quantities(self):
        if sum(t.copies for t in self.tags) > LIMIT:
            raise ValueError("На столе допускается до 48 бирок")
        if len({(t.item, t.instance) for t in self.tags}) < len(self.tags):
            raise ValueError("Для повторной печати экземпляра задайте число копий")
        return self


def matrix(value):
    qr = QRCode(None, QRErrorCorrectLevel.M)
    # A lowercase scheme is recognised by phone cameras. Keeping only that
    # segment in byte mode saves a QR version on the portal's domain.
    scheme, separator, rest = value.partition("://")
    if separator:
        qr.addData(QR8bitByte(scheme + separator))
        value = rest
    qr.addData(QRAlphaNum(value))
    qr.make()
    return ["".join("1" if v else "0" for v in row) for row in qr.modules]


def holder(tag):
    """Cross sections (x, inner radius, outer radius), mirrored across y=0."""
    if tag.mount == "tape":
        return []
    if tag.mount == "eye":
        # 3.8 x 5.2 mm rounded through-slot. The long axis runs along the edge.
        sections = [(0, 0, 5.5), (1.0, 0, 4.6), (1.8, 0, 4.4)]
        for i in range(17):
            angle = math.pi * i / 16
            inner = 2.6 * math.sin(angle) if i not in (0, 16) else 0
            sections.append((4.0 - 1.9 * math.cos(angle), inner, 4.4))
        return sections + [(6.5, 0, 4.2), (7.2, 0, 3.65), (7.7, 0, 2.85), (7.9, 0, 1.7)]

    # Two cantilevers flex in XY. Rounded relief at the root, circular seat,
    # constriction and tapered entry. The measured OD is independent of connector type.
    d = tag.diameter
    r = (d + 0.25) / 2
    lip = (d - min(1.45, 0.20 * d)) / 2
    wall = 1.35
    seat = 10.5 + 0.65 * d
    angle = math.acos(lip / r)
    neck = seat - r * math.sin(angle)
    root = min(lip, 1.15)
    sections = [(0, 0, lip + wall + 1.55), (0.65, 0, lip + wall + .9),
                (1.2, 0, lip + wall + .45)]
    # Keep the long section thin even for large diameters. A tapered solid
    # wedge at the root would concentrate all of the flex at the seat.
    if lip > root:
        sections.append((1.35, lip - root, lip + wall + .35))
    for i in range(1, 7):
        a = i * math.pi / 12
        sections.append((1.35 + root * (1 - math.cos(a)), lip - root + root * math.sin(a),
                         lip + wall + .35 * math.cos(a)))
    sections.append((neck - 1.0, lip, lip + wall))
    for i in range(-8, 9):
        a = i * angle / 8
        sections.append((seat + r * math.sin(a), r * math.cos(a), r + wall))
    x = sections[-1][0]
    return sections + [(x + .4, lip, r + wall), (x + 1.45, r + .10, r + wall),
                       (x + 1.85, r + .3, r + wall - .15)]


@dataclass
class Shape:
    rows: list[str]
    pitch: float
    side: float
    tab: list
    width: float


def shape(tag, payload, pitch):
    rows = matrix(payload)
    side = (len(rows) + 8) * pitch
    tab = holder(tag)
    return Shape(rows, pitch, side, tab, side + (tab[-1][0] if tab else 0))


def layout(plate, payloads):
    """Stable input order. Try different row lengths and minimise the longer span."""
    pitch = PITCH[plate.size]
    shapes = [shape(tag, payload, pitch) for tag, payload in zip(plate.tags, payloads, strict=True)]
    indexes = [i for i, tag in enumerate(plate.tags) for _ in range(tag.copies)]
    options = []
    for cols in range(1, len(indexes) + 1):
        positions = []
        width = y = 0
        for offset in range(0, len(indexes), cols):
            row = indexes[offset:offset + cols]
            x = 0
            for i in row:
                positions.append((i, x, y))
                x += shapes[i].width + GAP
            width = max(width, x - GAP)
            y += max(shapes[i].side for i in row) + GAP
        height = y - GAP
        options.append((max(width, height), width, height, positions))
    span, width, height, positions = min(options)
    require(span <= USABLE, "Бирки выходят за рабочую зону A1. Уменьшите партию или размер кода.")
    return shapes, {"width": round(width, 2), "height": round(height, 2), "positions": positions}


def cycle(points):
    return zip(points, points[1:] + points[:1])


def point(x, y):
    # Reconcile rotated corners and neighbouring cell vertices before forming a mesh.
    return round(x, 6), round(y, 6)


def terraces(model):
    """Yield CCW convex top polygons. Shared edges are paired by triangles()."""
    step = model.pitch
    rows = model.rows[::-1]  # QR row zero is north when seen from the top
    n = len(rows)
    half, code = model.side / 2, n * step / 2

    # A pair of diagonally touching dark pixels would share a vertical edge.
    # Chamfer just these corners and fill the recessed diamond between them.
    crossings = set()
    for j in range(1, n):
        for i in range(1, n):
            if {rows[j-1][i-1:i+1], rows[j][i-1:i+1]} == {"10", "01"}:
                crossings.add((i, j))
    cut = .14 * step
    for i, j in sorted(crossings):
        x, y = i * step - code, j * step - code
        yield BASE, [point(x-cut, y), point(x, y-cut), point(x+cut, y), point(x, y+cut)]
    for j, row in enumerate(rows):
        for i, bit in enumerate(row):
            polygon = []
            corners = [(i,j), (i+1,j), (i+1,j+1), (i,j+1)]
            for k, (a,b) in enumerate(corners):
                x, y = a * step - code, b * step - code
                if (a,b) in crossings:
                    for u,v in (corners[k-1], corners[(k+1) % 4]):
                        polygon.append(point(x + (u-a)*cut, y + (v-b)*cut))
                else:
                    polygon.append(point(x,y))
            yield TOP if bit == "1" else BASE, polygon

    # Four trapezoids give an uninterrupted 4-module quiet zone with rounded corners.
    radius = 1.4
    outer = []
    for i in range(5):
        angle = math.pi * i / 16
        outer.append((half - radius + radius*math.cos(angle), half - radius + radius*math.sin(angle)))
    edge = [(x,-y) for x,y in reversed(outer)] + outer
    inside = [(code,code - i*step) for i in range(n+1)]
    for a,b in ((1,0), (0,1), (-1,0), (0,-1)):
        points = edge
        if model.tab and a == 1:
            reach = model.tab[0][2]
            points = edge[:5] + [(half,-reach), (half,0), (half,reach)] + edge[5:]
        yield BASE, [point(x*a-y*b, x*b+y*a) for x,y in points + inside]

    for (x,i,o), (u,j,p) in zip(model.tab, model.tab[1:]):
        strip = [(x,i), (u,j), (u,p), (x,o)]
        yield HOLDER, [point(half+t,h) for t,h in strip]
        yield HOLDER, [point(half+t,-h) for t,h in reversed(strip)]


def triangles(model):
    edges = {}

    def wall(a, b, low, high):
        # Split the tab's outside wall at BASE to match the joint to the plate.
        heights = [low, *([BASE] if low < BASE < high else []), high]
        for z,w in zip(heights, heights[1:]):
            yield (*a,z), (*b,z), (*b,w)
            yield (*a,z), (*b,w), (*a,w)

    for z, polygon in terraces(model):
        if len(polygon) == 4:
            faces = [(polygon[0], polygon[1], polygon[2]), (polygon[0], polygon[2], polygon[3])]
        else:
            center = point(*(sum(axis)/len(polygon) for axis in zip(*polygon)))
            faces = [(center, a, b) for a,b in cycle(polygon)]
        for a,b,c in faces:
            yield (*a,z), (*b,z), (*c,z)
            yield (*c,0), (*b,0), (*a,0)
        for a,b in cycle(polygon):
            other = edges.pop((b,a), None)
            if other is None:
                edges[a,b] = z
            elif z != other:
                if z > other:
                    yield from wall(a,b,other,z)
                else:
                    yield from wall(b,a,z,other)
    for (a,b), z in edges.items():
        yield from wall(a,b,0,z)


def stl(shapes, bed):
    """Binary STL. Each label is one closed, disconnected component of one plate."""
    stream = io.BytesIO()
    stream.write(b"TeXgroup QR | mm | PLA | relief up".ljust(84, b"\0"))
    facet = struct.Struct("<12fH")
    for i,x,y in bed["positions"]:
        model = shapes[i]
        dx, dy = x + model.side/2, bed["height"] - y - model.side/2
        for a,b,c in triangles(model):
            ux,uy,uz = (j-k for j,k in zip(b,a))
            vx,vy,vz = (j-k for j,k in zip(c,a))
            nx,ny,nz = uy*vz-uz*vy, uz*vx-ux*vz, ux*vy-uy*vx
            length = math.hypot(nx,ny,nz)
            stream.write(facet.pack(nx/length, ny/length, nz/length,
                                    a[0]+dx,a[1]+dy,a[2], b[0]+dx,b[1]+dy,b[2],
                                    c[0]+dx,c[1]+dy,c[2], 0))
    total = (stream.tell() - 84) // facet.size
    stream.seek(80)
    stream.write(struct.pack("<I", total))
    return stream.getvalue()
