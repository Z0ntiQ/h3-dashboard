#!/usr/bin/env python3
"""Матрица доказательств h3-dashboard: одна строка на команду.
Ждёт запущенный сервер: DASH_URL=http://127.0.0.1:PORT python3 matrix.py
Идемпотентна из любого состояния; ждёт переход поллингом 0.4 с; прогон дважды."""

import json
import os
import sys
import time
import urllib.request
import uuid

BASE = os.environ.get("DASH_URL", "http://127.0.0.1:18791")
POLL = 0.4
WAIT = 30.0


def get_state():
    with urllib.request.urlopen(BASE + "/api/state", timeout=10) as r:
        return json.load(r)


def cmd(name, arg=None):
    body = json.dumps({"cmd": name, "arg": arg or {}}).encode()
    req = urllib.request.Request(
        BASE + "/api/cmd", data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def upload(name):
    boundary = "----m" + uuid.uuid4().hex
    payload = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{name}"\r\nContent-Type: image/png\r\n\r\n'
            "\x89PNG\r\n\x1a\nfake\r\n--{boundary}--\r\n"
        )
        .replace("{boundary}", boundary)
        .encode()
    )
    req = urllib.request.Request(
        BASE + "/api/upload",
        data=payload,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def wait_for(pred, timeout=WAIT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            s = get_state()
            if pred(s):
                return s
        except Exception:
            pass
        time.sleep(POLL)
    return None


def dig(state, path):
    cur = state
    for part in path.split("."):
        if part.isdigit():
            part = int(part)
        try:
            cur = cur[part]
        except (KeyError, IndexError, TypeError):
            return None
    return cur


# строки: (id, подготовка, команда, поле, ожидаемое после, обратная команда)
def rows():
    return [
        (
            "set.gpu",
            None,
            ("settings.set", {"key": "gpu", "value": 1}),
            "settings.gpu",
            1,
            ("settings.set", {"key": "gpu", "value": 0}),
        ),
        (
            "set.mode",
            None,
            ("settings.set", {"key": "mode", "value": "fl2va"}),
            "settings.mode",
            "fl2va",
            ("settings.set", {"key": "mode", "value": "t2va"}),
        ),
        (
            "set.canvas",
            None,
            ("settings.set", {"key": "canvas", "value": [768, 512]}),
            "settings.canvas",
            [768, 512],
            ("settings.set", {"key": "canvas", "value": [384, 256]}),
        ),
        (
            "set.frames",
            None,
            ("settings.set", {"key": "frames", "value": 121}),
            "settings.frames",
            121,
            ("settings.set", {"key": "frames", "value": 56}),
        ),
        (
            "set.steps",
            None,
            ("settings.set", {"key": "steps", "value": 30}),
            "settings.steps",
            30,
            ("settings.set", {"key": "steps", "value": 50}),
        ),
        (
            "set.seed",
            None,
            ("settings.set", {"key": "seed", "value": 7}),
            "settings.seed",
            7,
            ("settings.set", {"key": "seed", "value": 42}),
        ),
        (
            "set.rough",
            None,
            ("settings.set", {"key": "rough_mode", "value": 1}),
            "settings.rough_mode",
            1,
            ("settings.set", {"key": "rough_mode", "value": 0}),
        ),
        (
            "set.vram",
            None,
            ("settings.set", {"key": "vram_budget_mb", "value": 4096}),
            "settings.vram_budget_mb",
            4096,
            ("settings.set", {"key": "vram_budget_mb", "value": 6144}),
        ),
        (
            "set.ram",
            None,
            ("settings.set", {"key": "ram_budget_mb", "value": 1556}),
            "settings.ram_budget_mb",
            1556,
            ("settings.set", {"key": "ram_budget_mb", "value": 2048}),
        ),
        (
            "set.outname",
            None,
            ("settings.set", {"key": "out_name", "value": "matrix_out"}),
            "settings.out_name",
            "matrix_out",
            ("settings.set", {"key": "out_name", "value": ""}),
        ),
        (
            "set.refine",
            None,
            ("settings.set", {"key": "refine_strength", "value": 0.3}),
            "settings.refine_strength",
            0.3,
            ("settings.set", {"key": "refine_strength", "value": 0.45}),
        ),
        (
            "set.lora",
            None,
            (
                "settings.set",
                {
                    "key": "lora",
                    "value": {"file": "x.safetensors", "strength": 0.5, "preset": "p"},
                },
            ),
            "settings.lora.file",
            "x.safetensors",
            (
                "settings.set",
                {
                    "key": "lora",
                    "value": {"file": None, "strength": 0.8, "preset": None},
                },
            ),
        ),
        (
            "prompt.desc",
            None,
            ("prompt.set", {"field": "description", "text": "матричный текст"}),
            "settings.prompt.description",
            "матричный текст",
            ("prompt.set", {"field": "description", "text": ""}),
        ),
        (
            "prompt.snd",
            None,
            ("prompt.set", {"field": "soundscape", "text": "тишина"}),
            "settings.prompt.soundscape",
            "тишина",
            ("prompt.set", {"field": "soundscape", "text": ""}),
        ),
        (
            "prompt.music",
            None,
            ("prompt.set", {"field": "music", "text": "пианино"}),
            "settings.prompt.music",
            "пианино",
            ("prompt.set", {"field": "music", "text": ""}),
        ),
        (
            "template.load",
            None,
            ("template.load", {"id": "t2va-teapot"}),
            "settings.mode",
            "t2va",
            ("prompt.set", {"field": "description", "text": ""}),
        ),
        (
            "preset.apply",
            ("settings.set", {"key": "mode", "value": "t2va"}),
            ("preset.apply", {"id": "test-fast"}),
            "settings.frames",
            16,
            ("preset.apply", {"id": "safe-2060"}),
        ),
        (
            "input.attach",
            None,
            ("input.attach", {"slot": "first", "filename": UPLOAD_NAME}),
            "inputs.first",
            UPLOAD_NAME,
            ("input.clear", {"slot": "first"}),
        ),
        (
            "input.clear",
            ("input.attach", {"slot": "first", "filename": UPLOAD_NAME}),
            ("input.clear", {"slot": "first"}),
            "inputs.first",
            None,
            None,
        ),
        (
            "job.invalid",
            ("prompt.set", {"field": "description", "text": ""}),
            ("job.start", {}),
            "validation.ok",
            False,
            None,
        ),
        (
            "job.cancel",
            ("prompt.set", {"field": "description", "text": "старт для отмены"}),
            ("job.start", {}),
            "queue.0.status",
            "running",
            ("job.clear_done", {}),
        ),
        (
            "job.done",
            ("prompt.set", {"field": "description", "text": "матричный прогон"}),
            ("job.start", {}),
            "queue.0.status",
            "done",
            ("job.clear_done", {}),
        ),
        ("job.cleardone", None, ("job.clear_done", {}), "queue", [], None),
        (
            "gallery.delete",
            None,
            ("__gallery_delete__", {}),
            "gallery",
            "shrinks",
            None,
        ),
        (
            "service.rescan",
            None,
            ("service.rescan", {}),
            "service.tmpdir_free_mb",
            "number",
            None,
        ),
        ("unknown_cmd", None, ("__unknown__", {}), "unknown", 400, None),
    ]


UPLOAD_NAME = (
    "matrix_first.png"  # заменяется фактическим именем из ответа /api/upload в main()
)


def run_once():
    global UPLOAD_NAME
    UPLOAD_NAME = upload(UPLOAD_NAME.split(".")[0] + ".png")["filename"]
    results = []
    for rid, prep, (cname, carg), field, expect, rev in rows():
        try:
            if prep:
                cmd(*prep)
            if cname == "__unknown__":
                st, _ = cmd("no_such_cmd", {})
                ok = st == 400
                results.append((rid, ok, f"http={st}"))
                continue
            if cname == "__gallery_delete__":
                s0 = get_state()
                gal = dig(s0, "gallery") or []
                if not gal:
                    results.append((rid, False, "gallery empty"))
                    continue
                _, r = cmd("gallery.delete", {"name": gal[0]["name"]})
                s1 = wait_for(lambda s, gal=gal: len(s.get("gallery", [])) < len(gal))
                results.append(
                    (
                        rid,
                        s1 is not None,
                        f"{len(gal)}->{len(s1['gallery']) if s1 else '?'}",
                    )
                )
                continue
            _, r = cmd(cname, carg)
            if expect == 400:
                results.append((rid, False, str(r)))
                continue
            if field == "queue" and expect == []:
                s1 = wait_for(lambda s: s.get("queue") == [])
            elif field.endswith("status") and expect == "running":
                s1 = wait_for(
                    lambda s: (dig(s, "queue.0.status") or "") in ("running", "done")
                )
                if s1 and rev:
                    jid = dig(s1, "queue.0.id")
                    cmd("job.cancel", {"id": jid})
                    s2 = wait_for(
                        lambda s: (
                            not s.get("queue")
                            or dig(s, "queue.0.status") == "cancelled"
                            or all(
                                j["status"] in ("cancelled", "done", "failed")
                                for j in s.get("queue", [])
                            )
                        )
                    )
                    results.append((rid, s2 is not None, "cancelled ok"))
                    if rev:
                        cmd(*rev)
                    continue
            elif expect == "number":
                s1 = wait_for(lambda s, field=field: isinstance(dig(s, field), (int, float)))
            elif expect == "shrinks":
                s1 = None
            else:
                s1 = wait_for(lambda s, field=field, expect=expect: dig(s, field) == expect)
            ok = s1 is not None
            detail = (
                f"{field}={dig(s1, field)!r}" if s1 else f"{field} не стал {expect!r}"
            )
            if ok and rev:
                cmd(*rev)
            results.append((rid, ok, detail))
        except Exception as e:  # noqa: BLE001
            results.append((rid, False, f"EXC {e}"))
    return results


def main():
    get_state()  # гейт готовности
    upload(UPLOAD_NAME)
    total_fail = 0
    for run_no in (1, 2):
        res = run_once()
        fails = [r for r in res if not r[1]]
        print(f"=== ПРОГОН {run_no}: {len(res) - len(fails)}/{len(res)} PASS ===")
        for rid, ok, detail in res:
            if not ok:
                print(f"FAIL {rid}: {detail}")
        total_fail += len(fails)
    sys.exit(1 if total_fail else 0)


if __name__ == "__main__":
    main()
