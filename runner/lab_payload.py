"""Source sent as data to the disposable Python container. Never import from the portal."""


def pull(config, cursor, fetch):
    import contextlib
    import io
    import json
    rows = config["rows"]
    text = config.get("text", "")
    inputs = {"rows":rows, "header":rows[0] if rows else [], "data":rows[1:], "text":text}
    supplied = set()
    if rows:
        supplied.update(("rows", "data", "header"))
    if text:
        supplied.add("text")
    printed_table = None

    class Scope(dict):
        # Detect a program that replaced the supplied variables with examples
        # before ever reading the real input. This is a result check inside the sandbox.
        read_input = False

        def __getitem__(self, name):
            value = super().__getitem__(name)
            if name in supplied and value is inputs[name]:
                self.read_input = True
            return value

    def is_table(value):
        return isinstance(value, list) and bool(value) and all(isinstance(r, (list, tuple)) for r in value)

    def display(*values, **options):
        nonlocal printed_table
        if len(values) == 1 and not options and is_table(values[0]):
            printed_table = values[0]
        print(*values, **options)

    scope = Scope(inputs, __name__="__main__", print=display)
    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            exec(compile(config["code"], "<calculation>", "exec"), scope)
        if supplied and not scope.read_input:
            raise ValueError("Программа не прочитала источник. Используй готовые переменные "
                             + ", ".join(sorted(supplied)) + ", не задавай собственные входные данные.")
        result = scope.get("result")
        output = captured.getvalue().strip()
        # Preserve a printed table as data without evaluating the text of stdout.
        table = None
        if result is None and printed_table is not None and output == str(printed_table):
            table = printed_table
            output = ""
        elif is_table(result):
            table = result
            if output and output == str(table):
                output = ""
        elif isinstance(result,list) and any(isinstance(row,(list,tuple)) for row in result):
            raise ValueError("В result смешаны строки и значения. Верни только список строк одинаковой ширины.")
        elif result is not None and not output:
            # Explicit output may already contain the answer rounded or formatted for the user.
            output = str(result)
        data = {"text":output.strip()[:6000], "rows":table}
        if len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode())>512000:
            raise ValueError("Сократите результат")
    except Exception as exc:
        data = {"error":type(exc).__name__ + " " + str(exc)[:300]}
    return {"complete":True,"cursor":None,"records":[
        {"entity":"output","external_id":"1","version":"1","data":data}
    ]}
