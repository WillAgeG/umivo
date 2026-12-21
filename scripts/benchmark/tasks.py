"""Tasks and deterministic inputs from the original B1–B4 run."""
import csv
import random
import sys
from pathlib import Path


def prompt(task: str, kb_url: str = "", crm: str = "") -> str:
    PYTHON_EXE = sys.executable
    CRM_STDIO = crm
    return {
        "B1": (
            "Сделай презентацию на русском языке «Сравнение Python веб-фреймворков в 2026: FastAPI vs Litestar vs Django»:\n"
            "1) Найди через `web_search` актуальные факты/версии/особенности FastAPI, Litestar и Django (достаточно 2–3 параллельных поисковых запросов).\n"
            "2) Сгенерируй через `generate_image` тёмную технологичную обложку 16:9 (`1536x1024`, quality `low`) в `presentation/cover.png`.\n"
            "3) Сверстай 5-слайдовую презентацию в `presentation/deck.html` (16:9 слайды с навигацией клавишами ←/→ и кнопками, обложка с `cover.png`, сравнительная таблица, SVG-диаграмма плюсов/производительности, рекомендации, список источников со ссылками из поиска).\n"
            "4) Открой `presentation/deck.html` через `browser`, проверь отсутствие ошибок консоли, пролистай до 3-го слайда и сделай скриншот `presentation/slide3_check.png`."
        ),
        "B2": (
            "Создай современный интерактивный лендинг для SaaS-платформы аналитики «PulseGrid» в папке `site/` (`index.html`, `styles.css`, `app.js`):\n"
            "1) Hero-секция с встроенным SVG-графиком метрик, переключатель темы Dark/Light, секция тарифов с переключателем Месяц/Год (-20%) и ползунком количества мест (1–50), который динамически пересчитывает итоговую сумму.\n"
            "2) Модальное окно «Запросить демо» с валидацией email и сообщением об успешной отправке.\n"
            "3) Открой `site/index.html` через `browser`, проверь отсутствие ошибок в консоли, проверь в браузере переключение на Год + изменение мест + открытие и отправку формы демо, и сохрани 2 скриншота: `site_desktop.png` (desktop) и `site_mobile.png` (mobile viewport)."
        ),
        "B3": (
            f"Подключи с нуля два новых MCP-сервера (не Figma):\n"
            f"1) `crm_db` (persistent stdio): `{PYTHON_EXE} {CRM_STDIO}` (обязательно с `--persistent`, чтобы тикеты сохранялись между вызовами)\n"
            f"2) `docs_kb` (HTTP): `{kb_url}`\n"
            f"Затем выполни комплаенс-аудит SLA (можно в одном Python-скрипте через `umivo.mcp_bridge` или CLI):\n"
            f"- Получи клиентов и заказы из `crm_db`, правила SLA из `docs_kb`.\n"
            f"- Найди все заказы, нарушившие `max_delivery_hours` для своего тарифа, и рассчитай штраф `amount_rub * penalty_pct / 100`.\n"
            f"- Для каждого нарушения создай тикет через `crm_db.add_ticket`, проверь `crm_db.list_tickets`.\n"
            f"- Запиши итог аудита через `docs_kb.log_audit_event` (`breach_count`, `total_penalty_rub`, `summary`).\n"
            f"- Сохрани таблицу нарушений в `sla_report.csv` и выведи в ответе количество нарушений и точную общую сумму штрафов в рублях."
        ),
        "B4": (
            "1) Прочитай `analyze.py` через `file_edit` и исправь все 3 бага (`status == 'paid'`, дедупликация по `invoice_id`, точный подсчёт `invoices` и формула `margin_pct = round((rev - cost) / rev * 100, 2)`).\n"
            "2) Запусти `$UMIVO_PYTHON analyze.py` и проверь JSON-вывод.\n"
            "3) Нарисуй с помощью Pillow (`PIL`, доступен в `$UMIVO_PYTHON`) аккуратную PNG-диаграмму выручки по категориям в `revenue_chart.png` (800x450, подписи, значения).\n"
            "4) Запиши краткий аналитический отчёт в `executive_report.md` с точными цифрами и ссылкой на диаграмму `![Выручка](revenue_chart.png)`."
        ),
    }[task]


def setup_b4(wd: Path) -> None:
    rng = random.Random(2026)
    rows = []
    cats = [("Cloud", 0.72), ("Desktop", 0.80), ("Support", 0.65)]
    for i in range(1, 281):
        cat, margin_base = cats[i % 3]
        rev = rng.randint(1000, 15000)
        cost = int(rev * (1 - margin_base))
        day = f"2026-{(i % 6) + 1:02d}-{(i % 27) + 1:02d}"
        rows.append([f"INV-{i:04d}", day, cat, str(rev), str(cost), "paid"])
    # Inject 15 duplicate invoice rows + 5 refunded rows
    for dup in rows[:15]:
        rows.append(list(dup))
    for r in range(5):
        rows.append([f"INV-REF-{r}", "2026-03-10", "Cloud", "5000", "1000", "refunded"])
    with (wd / "sales.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["invoice_id", "date", "category", "revenue", "cost", "status"])
        w.writerows(rows)
    (wd / "analyze.py").write_text(
        "import csv, json\n"
        "def run():\n"
        "    total_rev = 0\n"
        "    total_cost = 0\n"
        "    by_cat = {}\n"
        "    with open('sales.csv', encoding='utf-8') as f:\n"
        "        for row in csv.DictReader(f):\n"
        "            # BUG 1: does not skip refunded status\n"
        "            # BUG 2: does not deduplicate invoice_id\n"
        "            rev = int(row['revenue'])\n"
        "            cost = int(row['cost'])\n"
        "            total_rev += rev\n"
        "            total_cost += cost\n"
        "            by_cat[row['category']] = by_cat.get(row['category'], 0) + rev\n"
        "    # BUG 3: wrong margin formula (cost / total_rev instead of (rev - cost) / rev * 100)\n"
        "    margin_pct = round(total_cost / total_rev * 100, 2)\n"
        "    out = {'invoices': 300, 'total_revenue': total_rev, 'total_cost': total_cost, 'margin_pct': margin_pct, 'by_category': by_cat}\n"
        "    print(json.dumps(out, indent=2))\n"
        "if __name__ == '__main__':\n"
        "    run()\n",
        encoding="utf-8",
    )
