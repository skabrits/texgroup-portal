"""Source sent as data to the disposable Python container. Never import from the portal."""


def pull(config, cursor, fetch):
    import contextlib
    import io
    import json
    scope = {"__name__":"__main__", "rows":config["rows"]}
    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            exec(compile(config["code"], "<calculation>", "exec"), scope)
        result = scope.get("result")
        output = captured.getvalue()
        table = None
        if isinstance(result,list) and result and isinstance(result[0],list):
            table = result
        elif result is not None:
            output += "\n" + str(result)
        data = {"text":output.strip()[:6000], "rows":table}
        if len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode())>512000:
            raise ValueError("Сократите результат")
    except Exception as exc:
        data = {"error":type(exc).__name__ + " " + str(exc)[:300]}
    return {"complete":True,"cursor":None,"records":[
        {"entity":"output","external_id":"1","version":"1","data":data}
    ]}
