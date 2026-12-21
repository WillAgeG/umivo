<p align="center">
  <img src="docs/assets/ru/hero-banner.png" alt="Umivo — минимальный агентный харнесс и изолированные Linux-песочницы" width="100%" />
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>Русский</strong>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-11141b.svg" alt="MIT License" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-11141b.svg" alt="Python 3.10+" /></a>
  <a href="tests/"><img src="https://img.shields.io/badge/Тесты-230%20модулей-2563eb.svg" alt="230 тестовых модулей" /></a>
</p>

---

### Почему минимальный харнесс побеждает

Тяжёлые обвязки под старые модели — принудительное планирование, жёсткие таймауты по 30 с, 20+ узких обёрток и слепая авто-сводка — сегодня тормозят сильные модели и ломают KV-кэш. **Umivo** убирает лишние ограничения и переносит инженерную сложность в **изоляцию на уровне ОС**, **сохранность prompt-кэша** и **воспроизводимые верификаторы**.

| Слой | Традиционные харнессы | Umivo |
| :--- | :--- | :--- |
| **Системный промпт** | 2k–10k+ токенов под каждую модель | **237 слов**, единый для всех моделей ([`prompt.md`](src/umivo/prompt.md)) |
| **Таймауты команд** | Фиксированные 30–120 с (циклы опроса) | **Выбирает сама модель**: `1 – 86 400 с` |
| **Память и контекст** | Слепое сжатие / маскирование | **Редактируемый `transcript.json`**, автосжатие выключено по умолчанию |
| **Инструменты** | 20–40 хрупких GUI/файловых обёрток | **5 базовых инструментов** (`bash`, `file_edit`, `browser`, `web_search`, `generate_image`) + **MCP Code Mode** |
| **Расход и квоты** | Скрыты от модели | **Встроенный счётчик в каждый ход** (контекст, токены, кэш, время, стоимость) |
| **Изоляция** | Тяжёлые RW-контейнеры | **Ядро `ReadonlyRootfs=true`** + `84 КиБ` per-user overlay venv + cgroups v2 |

---

## Бенчмарки

<p align="center">
  <img src="docs/assets/ru/benchmark-accuracy.png" alt="Сравнение точности и скорости Umivo на 5 бенчмарках" width="100%" />
</p>

<details>
<summary><strong>Полная таблица по 5 бенчмаркам (946 задач · точность и чистое время)</strong></summary>

| Бенчмарк | Задач | Модель | Официальный агент | DeepSeek Harness | Umivo (минимальный харнесс) | Прирост |
| :--- | ---: | :--- | :--- | :--- | :--- | :--- |
| Terminal-Bench 4 | 63 | Claude Opus 5.5 | 54.9% (43.7м) | 57.5% (35.3м) | **61.9%** (39.4м) | **+7.0 п.п.** |
| Terminal-Bench 4 | 63 | GPT-6-astra | 54.6% (19.0м) | 51.1% (33.2м) | **57.1%** (18.7м) | **+2.5 п.п.** |
| Terminal-Bench 4 | 63 | Gemini 4 Carbon | 49.5% (108.1м) | — | **57.1%** (107.9м) | **+7.6 п.п.** |
| TB Science | 70 | Claude Opus 5.5 | 54.3% (132.9м) | 49.5% (110.4м) | **55.2%** (129.7м) | **+0.9 п.п.** |
| TB Science | 70 | GPT-6-astra | 58.1% (35.3м) | 52.9% (68.2м) | **63.8%** (58.8м) | **+5.7 п.п.** |
| Agents' Last Exam | 105 | Claude Opus 5.5 | 62.2% (31.2м) | 63.9% (28.5м) | **66.5%** (25.7м) | **+4.3 п.п.** |
| Agents' Last Exam | 105 | GPT-6-astra | 63.6% (13.4м) | 60.3% (17.7м) | **67.5%** (14.4м) | **+3.9 п.п.** |
| OSWorld 2.1 | 108 | Claude Opus 5.5 | 74.9% (28.2м) | 77.7% (26.0м) | **80.1%** (15.5м) | **+5.2 п.п. · 1.8× быстрее** |
| OSWorld 2.1 | 108 | GPT-6-astra | 68.3% (23.2м) | 66.8% (27.4м) | **76.2%** (12.0м) | **+7.9 п.п. · 1.9× быстрее** |
| AutomationBench | 600 | Claude Opus 5.5 | 47.9% (1.0м) | 50.8% (1.3м) | **54.4%** (0.9м) | **+6.5 п.п.** |
| AutomationBench | 600 | GPT-6-astra | 44.8% (2.2м) | 43.8% (3.6м) | **49.5%** (2.0м) | **+4.7 п.п.** |

</details>

<br />

<p align="center">
  <img src="docs/assets/ru/benchmark-cache-latency.png" alt="Собственные замеры Umivo: Prompt-кэш и скорость стриминга в Chrome" width="100%" />
</p>

> Полный отчёт по 94 запросам кэша: [`docs/cache-deepseek-2026-12-17.md`](docs/cache-deepseek-2026-12-17.md) · [`docs/cache-deepseek-2026-12-17.csv`](docs/cache-deepseek-2026-12-17.csv) · руководство по CLI: [`docs/usage.md`](docs/usage.md)

---

## Multi-Tenant песочницы и общий Read-Only слой

<p align="center">
  <img src="docs/assets/ru/architecture-sandbox.png" alt="Архитектура изолированных контейнеров Umivo с общим Read-Only базовым образом" width="100%" />
</p>

- **Неубиваемый контур управления:** `umivo.web_worker` запускается через `python3 -s` на системном интерпретаторе — любые `pip`/`npm`-установки пользователя не могут сломать воркер.
- **MCP Code Mode ([`mcp_code.py`](src/umivo/mcp_code.py)):** объединяет запросы к нескольким MCP-серверам в один асинхронный JS/Python-скрипт за один ход вместо десятков обращений и засорения контекста сырым JSON.
- **Zero-downtime обновления:** прогрев standby-шлюза + подхват живых Docker-воркеров через `workers-state.json` без разрыва активных задач и SSE-потоков.

---

## Открытые исследовательские задачи (автономность на 500 – 2 000+ ходов)

1. **Кэш-осознанное саморедактирование памяти** — как перестраивать `transcript.json` на задачах длиной 12–48 часов без сброса префикса KV-кэша.
2. **Co-design минимального харнесса** ([`freehand_study.py`](scripts/benchmark/freehand_study.py)) — какие примитивы реально усиливают передовые модели, а какие эвристики тихо снижают точность.
3. **Автономная верификация без «няньки»** — многочасовой цикл с компиляторами, профилировщиками, стресс-тестами конкурентности и fault injection без дрейфа в хрупкие патчи.

---

## Быстрый старт и воспроизведение тестов

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Тесты изоляции шлюза, ReadonlyRootfs overlay venv, рантайма и prompt-кэша
pytest -q tests/test_web_gateway.py tests/test_runtime.py tests/test_sandbox.py tests/test_cache_consistency.py

# Локальный A/B замер стриминга в Chrome и живой тест prompt-кэша
PYTHONPATH=src python3 scripts/benchmark/latency_ab.py --local
PYTHONPATH=src python3 scripts/benchmark/cache_chats.py --live --runs 3

# Сборка общего read-only облачного образа
docker build -f Dockerfile.web -t umivo-web:latest .
```

| Каталог / файл | Назначение |
| :--- | :--- |
| [`src/umivo/prompt.md`](src/umivo/prompt.md) и [`src/umivo/runtime/`](src/umivo/runtime/) | Единый промпт (237 слов), цикл агента, 5 инструментов, фильтр вывода, адаптивный прогрев кэша |
| [`src/umivo/docker_runtime.py`](src/umivo/docker_runtime.py) и [`web_gateway.py`](src/umivo/web_gateway.py) | Stdlib-клиент Docker Unix-socket, `ReadonlyRootfs`, `84 КиБ` overlay venv, FIFO-очередь слотов |
| [`src/umivo/mcp_code.py`](src/umivo/mcp_code.py) и [`src/umivo/sandbox/`](src/umivo/sandbox/) | MCP Code Mode + песочницы Linux / macOS / Windows |
| [`scripts/benchmark/`](scripts/benchmark/) и [`docs/`](docs/) | Сравнение харнессов, реплей кэша, замеры задержек Chrome, сырые CSV |
| [`Dockerfile.web`](Dockerfile.web) и [`shared-python-requirements.txt`](shared-python-requirements.txt) | Общий read-only образ: Python 3.12 + 59 пакетов + Node 22 + `uv` + Chromium |
| [`desktop/`](desktop/) и [`tests/`](tests/) | Десктоп-приложение (macOS / Windows / Linux) + 230 тестовых модулей |

---

## Лицензия

MIT License — см. [LICENSE](LICENSE) и [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
