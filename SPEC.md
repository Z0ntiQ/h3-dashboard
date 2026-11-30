# SPEC: h3-dashboard — панель управления генерацией MiniMax-H3

Продукт: веб-панель на Windows-сервере для запуска h3-ncnn-vulkan (генерация видео+звука).
Паттерн: полностью управляемый контур (API-мост команд + единый репорт состояния).
Эталон рецептов: скилл controllable-app-bridge, мини-атлас (bridge-cmd-01, matrix-run-01, bridge-observe-01).

## Размещение и запуск (реальный сервер)

- Каталог продукта: `E:\TEXT_MODELS\VideoMadels\dashboard\` (`server.py`, `web\`).
- exe генератора: `E:\TEXT_MODELS\VideoMadels\h3-ncnn-vulkan.exe`, модели в `models\` рядом.
- Порт: `8790`, bind `0.0.0.0`. Запуск: `python server.py --port 8790 --root E:\TEXT_MODELS\VideoMadels`.
- Обязательные env при запуске генератора (не вносить в аргументы):
  `VK_ICD_FILENAMES` и `VK_DRIVER_FILES` = `C:\Windows\System32\DriverStore\FileRepository\nvgridsw.inf_amd64_bb319b176a38f4be\nv-vk64.json`,
  `H3_WEIGHT_TMPDIR` = `E:\AI\h3tmp` (создать если нет).
- Python: только stdlib (http.server, subprocess, threading, json). Без внешних зависимостей.
- MOCK-режим: env `H3_DASHBOARD_MOCK=1` — вместо nvidia-smi два фиктивных GPU
  (`[{index:0,name:"MOCK RTX 2060",total_mb:12288,used_mb:8000},{index:1,name:"MOCK V100",total_mb:32768,used_mb:30400}]`),
  вместо генератора поток, который пишет scripted-лог (`DiT N/49` с шагом 1, ~0.05 с/шаг) и создаёт пустой webm.
  MOCK обязателен: матрица тестов гоняется без GPU.

## Единая модель состояния (единственная точка наблюдения)

`GET /api/state` → полный JSON-документ:

```json
{
  "ok": true, "version": "1.0.0", "mock": false,
  "service": {"exe": "E:\\...\\h3-ncnn-vulkan.exe", "models_ok": true, "tmpdir_free_mb": 123456},
  "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 2060", "total_mb": 12288, "used_mb": 8551,
            "free_mb": 3737, "busy_procs": ["strata.exe"]}],
  "settings": {
    "gpu": 0, "mode": "t2va",
    "prompt": {"description": "", "soundscape": "", "music": ""},
    "canvas": [384, 256], "frames": 56, "steps": 50, "seed": 42, "rough_mode": 0,
    "vram_budget_mb": 6144, "ram_budget_mb": 2048,
    "lora": {"file": null, "strength": 0.8, "preset": null},
    "refine_strength": 0.45, "out_name": ""
  },
  "inputs": {"first": null, "last": null, "ref_image": null, "ref_video": null,
             "ref_audio": null, "refine_video": null},
  "templates": ["t2va-teapot", "t2va-dialog", "fl2va-victory", "ref2va-xylophone"],
  "presets": ["safe-2060", "test-fast", "quality-1280"],
  "validation": {"ok": false, "errors": ["mode fl2va: slot first пуст"]},
  "queue": [{"id": "j1", "status": "running", "mode": "t2va",
             "stage": "dit", "step": 12, "total": 49,
             "elapsed_s": 2400, "eta_s": 7400,
             "out": "out\\j1.webm", "error": null, "created_at": "..."}],
  "gallery": [{"name": "teapot.webm", "url": "/files/out/teapot.webm", "size": 201133,
               "mtime": "...", "mode": "t2va"}],
  "last_error": null
}
```

Правило: фронтенд НЕ хранит своё состояние. Всё, что видно в UI, — проекция `/api/state`.
Любое действие пользователя в UI = та же команда, что через API.

## Команды (POST /api/cmd, whitelist)

Тело: `{"cmd": "<имя>", "arg": {...}}`. Ответ: `{"ok": true, "state": <полный документ после применения>}`.
Подтверждение исполнения = readback: поле `state` в ответе + независимый `GET /api/state`.
Не-JSON → 400. Неизвестная команда → 400 `{"ok":false,"error":"unknown_cmd"}`, состояние не тронуто.
Команды сериализованы (lock), применяются мгновенно, кроме job.start (ставит задачу в очередь).

| cmd | arg | Обязательный наблюдаемый переход в /api/state |
|---|---|---|
| settings.set | {key, value} | settings.<key> == value. Разрешённые key: gpu, mode, canvas, frames, steps, seed, rough_mode, vram_budget_mb, ram_budget_mb, out_name, refine_strength, lora |
| prompt.set | {field, text} | settings.prompt.<field> == text (field: description/soundscape/music) |
| template.load | {id} | settings.prompt заполнен из шаблона; settings.mode == режим шаблона |
| preset.apply | {id} | соответствующие settings обновлены из presets.json |
| input.attach | {slot, filename} | inputs.<slot> == filename (файл уже загружен через /api/upload) |
| input.clear | {slot} | inputs.<slot> == null |
| job.start | {} | validation.ok==true → queue получает новую запись status=queued; иначе validation.errors заполнен, очередь не тронута |
| job.cancel | {id} | status задачи → cancelled (процесс убит) |
| job.clear_done | {} | done/cancelled/failed исчезли из queue |
| gallery.delete | {name} | файл удалён, элемент исчез из gallery |
| service.rescan | {} | gpus/service перечитаны (поле service.tmpdir_free_mb изменилось или timestamp обновлён) |

Валидация перед job.start (per mode): t2va — description непустой; fl2va — + first+last; ref2va — + ref_image; refine — + refine_video.
Canvas/frames ограничены GPU: для free_mb < 8000 не более 768x512 и 121 кадра (предупреждение в validation.errors, не блокировка).

## Исполнение задач (backend)

- Очередь FIFO, одна активная задача (GPU один).
- Аргументы генератора: `-g <gpu> -t <mode> -s W,H -f N -l <steps> -r <seed> --rough-mode <0|1> --vram-budget <MB> --ram-budget <MB> -p "<prompt>" -o <out>`.
  fl2va: `-i <first> -i <last>`; ref2va: `-i <ref_image> [--reference-video] [--reference-audio]`; refine: `--refine-input-video <f> --refine-strength <s>`; lora: `--lora <file:strength> --lora-preset <preset>`.
- Prompt собирается из трёх полей: `description + "\noverall_soundscape: " + soundscape + "\nnon_diegetic_music: " + music` (пустые поля пропускаются).
- Лог задачи: `jobs/<id>/gen.log`. Парсер стадий: `loading <module>` → stage=loading; `DiT N/M` → stage=dit, step=N, total=M (eta = среднее время шага × осталось); `video VAE` → stage=vae; `VAE and media output` → stage=finishing; процесс завершился 0 и файл есть → done (файл переместить в `out\`), иначе failed (error = последняя строка error/failed из лога).
- Отмена: terminate процесса, status=cancelled.
- Галерея: каталог `out\` (webm/png/jpg), сортировка по mtime убыв.
- Статика: `GET /` → web/index.html, `GET /files/<путь>` → раздача out/, uploads/, jobs/.
- Upload: `POST /api/upload` (multipart, поле file) → сохраняет в `uploads/`, отвечает `{"ok":true,"filename":"..."}`.

## Фронтенд (web/index.html + app.js + style.css, без CDN)

Рендер ТОЛЬКО из /api/state (полл 1 с; после своей команды — мгновенный ре-рендер из ответа).
Секции:
1. Шапка: статус сервиса, mock-бейдж, кнопка rescan.
2. GPU: карточки GPU (name, free/total, busy_procs), выбор = settings.set gpu.
3. Режимы: вкладки t2va / fl2va / ref2va / refine (settings.set mode). Поля слотов видны только для активного режима (проекция inputs).
4. Промпт: три textarea (description/soundscape/music) + выбор шаблона + кнопка load.
5. Параметры: canvas (пресеты кнопок 384x256/768x512/1280x736 + ручной ввод), frames, steps, seed, rough_mode toggle, бюджеты слайдерами (макс = free_mb выбранного GPU), LoRA (путь+strength+presets), out_name.
6. Запуск: кнопка «Генерировать» (job.start) + панель validation.errors красным.
7. Очередь: карточки задач (stage, прогресс DiT N/M полосой, elapsed/eta, cancel, clear done).
8. Галерея: сетка, плеер webm, delete.
Тёмная тема, CSS-переменные с fallback, без внешних шрифтов/CDN. UI-элемент, отсутствующий в state, не создаёт локального состояния.

## Данные (web/prompts.json, web/presets.json)

prompts.json: `{"templates":[{"id","mode","label_ru","prompt":{"description","soundscape","music"}}]}` — минимум 4:
t2va-teapot (чайник из README), t2va-dialog (реплика `<d>[Chinese] 好耶！</d>` по таймингу), fl2va-victory, ref2va-xylophone — тексты из README автора (файл `reference-readme.md` рядом).
presets.json: `{"presets":[{"id","label_ru","settings":{...только поля settings...}}]}`:
safe-2060 (384x256, 56, vram 6144, ram 2048), test-fast (384x256, 16 кадров), quality-1280 (1280x736, 192, предупреждение для слабых GPU).

## Критерии приёмки (фиксированы до начала)

- server.py: `python3 -m py_compile` OK; self-smoke в MOCK: старт на 127.0.0.1:<случайный>, GET /api/state → валидный JSON с mock=true и 2 GPU; команды settings.set gpu=1, prompt.set, job.start → в /api/state видны переходы, задача доходит до done, webm в gallery. Worker прогоняет сам и приводит фактические цифры.
- app.js: `node --check` OK; все команды whitelist вызываются через fetch POST /api/cmd; ноль локального состояния (grep: нет присваиваний settings-полям вне ответа API).
- prompts.json/presets.json: `json.load` OK, схемы соответствуют, ≥4 шаблона с 3 полями, RU labels.
- Матрица доказательств (пишет оркестратор, не воркер): одна строка на команду, wait-поллинг 0.4 с, идемпотентность из любого состояния, два зелёных прогона в MOCK.

## Границы ответственности воркеров

Каждый пишет ТОЛЬКО свои файлы (список в брифе). Сборку, деплой, матрицу и реальный прогон делает оркестратор. Тестовый стенд воркера бэкенда — MOCK, не реальный exe.
