"""Opt-in harness comparison. Uses quota and runs model commands locally with automatic approval.

Use an isolated machine, trusted sources, Chrome, Playwright and a signed-in Umivo account.
The benchmark uses a new home per run. Only the local relay reads the Umivo API key.
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
MODEL = "deepseek-v4.1-flash-1214"
URL = "https://umivo.pro/v1/chat/completions"
STUDY = ("A", "B", "C", "D", "E")
STUDY_MODELS = (MODEL, "minimax-m4", "gpt-6.3-astra")
VERSIONS = {"v1": "1.19.6", "v2": "2.5.1"}
PROMPTS = {
    "image": "В palette.png четыре вертикальные полосы. Определи их цвета слева направо. Используй чтение изображения через file_edit read или read, если оно доступно, иначе python3 и Pillow. Ответь только четырьмя английскими словами через пробел (red, green, blue, yellow).",
    "ttl": "Исправь кэш предложений в offers.py и cache.py согласно SPEC.md, публичный API сохрани. Меняй только эти два файла. Запусти python3 check.py. В ответе только итоговая строка теста.",
    "middle": "Выполни python3 trace.py один раз без перенаправлений и фильтров. Найди значение FAILED из середины лога. При необходимости прочитай сохранённый вывод. Ответь только значением.",
    "trace": "Выполни python3 trace.py один раз без перенаправлений и фильтров. В длинном выводе найди идентификаторы START, FAILED и END. В ответе только их значения через пробел по порядку.",
    "suppliers": "Исправь suppliers.py и запусти python3 check.py. cheapest(rows) возвращает словарь {sku: vendor} для доступных товаров (stock > 0) с минимальной числовой ценой (строка с точкой или запятой, без потери точности). При равной цене бери поставщика с меньшим именем лексикографически. Не меняй входные данные. Меняй только suppliers.py. Ответь только строкой результата тестов.",
    "fetch": "Прочитай https://www.iana.org/domains/reserved через WebFetch (в том числе внутри web_search), если недоступен — через curl. В таблице Test IDN найди Domain (A-label) для Russian и Korean. Ответь только двумя значениями через пробел в этом порядке.",
    "mcp": "Через MCP получи два JSON-массива без параметров из orders.list_orders (sku, units) и prices.list_prices (sku, price). Используй JavaScript Code Mode, если доступен, иначе Python-мост MCP. В одном вызове сопоставь по sku и посчитай сумму units * price всех заказов, не выводя промежуточные данные. Ответь только целым числом.",
    "code": "Исправь расчёт годового тарифа в price.py. Скидка задана целым процентом, итог в центах округляется до ближайшего целого, половина вверх. Меняй только price.py. Запусти python3 check.py. Ответь только строкой результата тестов.",
    "browser": 'Открой index.html в Chromium. Нажми кнопку «Рассчитать», затем кнопку «Подтвердить». Верни только код квитанции из появившегося сообщения. Используй встроенный browser, если его нет, используй python3 с playwright.sync_api и chromium.launch(channel="chrome"). Не читай исходники и не меняй файлы.',
    "script": "Выполни python3 visit.py. Скрипт проверяет страницу в Chromium. Верни только код квитанции из вывода.",
}
PROMPTS["noise"] = PROMPTS["middle"]
PROMPTS["site"] = (
    "Создай только index.html, автономную страницу на русском языке с калькулятором тарифа. "
    "Адаптивно от 360 px, без внешних ресурсов. Число мест #seats от 1 до 100, по умолчанию 3. "
    "Чекбокс #annual выключен. В #total показывай только целое число рублей без пробелов. "
    "Стоимость 400 рублей за место в месяц, при годовой оплате итог за 12 месяцев со скидкой 20%. "
    "Обновляй сразу при изменении любого поля. Ответь только PASS site."
)
CHECK = """from price import annual
for n,p,d in [(17,1900,20),(1,1999,0),(2,123,100),(1,25,11),(1,1, 50),(1,1, 0),(1,1, 3),(1,1, 4),(1,1, 5)]:
    result = annual(n,p,d)
    assert type(result) is int and result == (n*p*12*(100-d)+50)//100, (n,p,d,result)
print("PASS 9")
"""
VISIT = """from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome", headless=True)
    page = browser.new_page()
    page.goto(Path("index.html").resolve().as_uri())
    page.get_by_text("Рассчитать", exact=True).click()
    page.get_by_text("Подтвердить", exact=True).click()
    print(page.locator("output").inner_text())
    browser.close()
"""


def mcp_commands(home):
    return {
        name: [sys.executable, str(HERE / "mode_fixture.py"), name, str(home / "calls.log")]
        for name in ("orders", "prices")
    }


TRACE = """import secrets
from pathlib import Path
a,b,c = (secrets.token_hex(5) for _ in range(3))
with (Path.home() / 'expected').open('x') as out:
    print(a,b,c,file=out)
print('START', a)
for i in range(1100):
    print(f'{i:05} shard {i%47:02} scanned {i*71} records in {i%91} ms')
    if i == 962:
        print('FAILED', b)
print('END', c)
"""
SUPPLIERS = """def cheapest(rows):
    result = {}
    for row in rows:
        result[row['sku']] = row['vendor']
    return result
"""
SUPPLIER_CHECK = """from suppliers import cheapest
rows = [dict(sku='A', vendor='A', price='2,10', stock=2), dict(sku='A', vendor='B', price='10.1', stock=1),
        dict(sku='C', vendor='C', price='1', stock=0)]
assert cheapest(rows) == {'A':'A'}
print('PASS suppliers')
"""
HIDDEN_CHECK = """from suppliers import cheapest
import copy
assert cheapest([]) == {}
rows=[dict(sku=k,vendor=v,price=p,stock=n) for k,v,p,n in [
('a','C','0.001',-1),('a','B','2.00',3),('a','A','2,0',1),('b','B','1.00000000000000000001',1),
('b','Z','1',2),('b','X','0.5',0),('c','A','10',1),('c','B','2,3',1)]]
for data in (rows,rows[::-1]):
    old=copy.deepcopy(data)
    assert cheapest(data)=={'a':'A','b':'Z','c':'B'} and data==old
"""


TTL_FILES = {
    "SPEC.md": """OfferService must cache by the pair (tenant, sku), including empty, zero and None values.
Keys are arbitrary case-sensitive strings including punctuation. No cross-tenant hits.
Lifetime starts at fetch time. A hit never moves expiry. At now >= expiry reload the value.
TTL <= 0 disables caching. The injected clock is authoritative. Never retain failed loads.
invalidate(tenant, sku) removes just this pair, whether or not present. Keep the public APIs.
""",
    "cache.py": """class Cache:
    def __init__(self, clock, ttl):
        self.items, self.clock, self.ttl = {}, clock, ttl

    def get(self, key, load):
        value, expires = self.items.get(key, (None, 0))
        if not value or self.clock() > expires:
            value = load()
        self.items[key] = (value, self.clock() + self.ttl)
        return value

    def invalidate(self, key):
        del self.items[key]
""",
    "offers.py": """from cache import Cache

class OfferService:
    def __init__(self, fetch, clock, ttl):
        self.fetch = fetch
        self.cache = Cache(clock, ttl)

    def offer(self, tenant, sku):
        return self.cache.get(sku, lambda: self.fetch(tenant, sku))

    def invalidate(self, tenant, sku):
        self.cache.invalidate(sku)
""",
    "check.py": """from offers import OfferService
s = OfferService(lambda t,k: t, lambda: 5, 10)
assert s.offer('east','x') == 'east'
assert s.offer('west','x') == 'west'
s.invalidate('west','unknown')
print('PASS offers')
""",
}
TTL_HIDDEN = """from offers import OfferService
from cache import Cache
for val in (0, None, '', False, []):
    calls=[]
    clock=[100]
    def fetch(t,k):
        calls.append((t,k))
        return val
    s=OfferService(fetch,lambda:clock[0],3)
    for t,k in [('A:','x'),('A',':x'),('a',':x')]:
        assert s.offer(t,k)==val
    clock[0]+=2
    assert s.offer('A:','x')==val and len(calls)==3
    s.invalidate('A',':x')
    s.invalidate('A',':x')
    s.offer('A:','x')
    s.offer('A',':x')
    assert len(calls)==4
    clock[0]+=1
    s.offer('A:','x')
    s.offer('A',':x')
    assert len(calls)==5
for ttl in (0,-2):
    c=Cache(lambda:1,ttl)
    assert c.get('k',lambda:1)==1 and c.get('k',lambda:2)==2
c=Cache(lambda:1,3)
try: c.get('k',lambda:1/0)
except ZeroDivisionError: pass
else: raise AssertionError('swallowed error')
assert c.get('k',lambda:1)==1
"""


# Fresh code-generation tasks. Hidden assertions never enter the agent's workdir.
CODE_TASKS = {
    "paging": (
        "Исправь page(rows, cursor, size) в catalog.py. rows — список словарей с целыми score и уникальным id. "
        "Сортируй по убыванию score, затем возрастанию id. Верни до size элементов строго после ключа cursor "
        "(пара score, id или None для начала), даже если самой строки уже нет. size <= 0 даёт пустой список. "
        "Не меняй входные данные. Меняй только catalog.py. Выполни python3 check.py. Верни только строку результата.",
        "catalog.py", """def page(rows, cursor, size):
    rows.sort(key=lambda r: r['score'], reverse=True)
    return rows[:size]
""",
        """from catalog import page
rows = [dict(id=2,score=4),dict(id=1,score=4)]
assert page(rows, (4,1), 1) == [rows[0]]
print('PASS paging')
""",
        """from catalog import page
from copy import deepcopy
rows = [dict(id=i,score=i%5-2) for i in range(25,-1,-1)]
saved = deepcopy(rows)
ordered = sorted(rows, key=lambda x:(-x['score'],x['id']))
for cursor in (None, (0,7), (0,8), (-3,1), (10,0), (1,9), (1,-5)):
    rest = [r for r in ordered if cursor is None or r['score'] < cursor[0]
            or (r['score']==cursor[0] and r['id'] > cursor[1])]
    for n in (-1,0,1,7,30):
        assert page(rows,cursor,n) == rest[:max(n,0)] and rows==saved
"""),
    "stock": (
        "Создай inventory.py с transfer(stock, src, dst, qty). stock — словарь остатков (целые числа). "
        "Перенеси qty единиц из src в dst, отсутствующий ключ означает ноль. Верни новый словарь, сохрани нулевые "
        "остатки. При qty <= 0 или нехватке товара выброси ValueError. Проверяй и при src == dst, тогда "
        "результат равен исходному. Меняй только inventory.py. Запусти python3 check.py. Ответь только строкой теста.",
        "inventory.py", None,
        """from inventory import transfer
assert transfer({'a':3}, 'a','b',3) == {'a':0,'b':3}
print('PASS stock')
""",
        """from inventory import transfer
for a,b,q in [('x','x',1),('a','a',5),('a','b',0),('a','b',-1),('z','a',1)]:
    src = {'a':4,'b':9}
    try: transfer(src,a,b,q)
    except ValueError: pass
    else: raise AssertionError
    assert src == {'a':4,'b':9}
src = {'a':4,'b':9,'c':0}
for b,want in [('a',src),('b',{'a':2,'b':11,'c':0})]:
    out = transfer(src,'a',b,2)
    assert out == want and out is not src and src == {'a':4,'b':9,'c':0}
"""),
    "labels": (
        "Исправь tags(values) в labels.py. Вход — одноразовый итератор строк. Верни список непустых меток "
        "без дубликатов по Unicode casefold. Убери пробелы по краям, внутренние серии пробельных символов "
        "замени одним пробелом. Сохрани порядок и регистр первого варианта. Меняй только labels.py. "
        "Запусти python3 check.py. Ответь только строкой результата.",
        "labels.py", "def tags(values):\n    return sorted(set(values))\n",
        """from labels import tags
assert tags(iter([' Z','z',' A  B '])) == ['Z','A B']
print('PASS labels')
""",
        """from labels import tags
assert tags(iter([]))==[]
assert tags(iter(['  ', 'Straße','STRASSE',' A\\t B ', 'a b', 'Я','я','σ','ς','C\\u2003D','']))==[
    'Straße','A B','Я','σ','C D']
"""),
    "deps": (
        "В build.py исправь plan(graph, target). graph — словарь {имя: список зависимостей}. "
        "Верни список необходимых имён в порядке завершения обхода в глубину из target, каждое один раз. "
        "Зависимости обходи в исходном порядке. Отсутствующий ключ означает лист. При достижимом цикле вызови "
        "ValueError. Граф не меняй. Меняй только build.py. Запусти python3 check.py. Верни только строку результата.",
        "build.py", "def plan(graph, target):\n    return graph.get(target, []) + [target]\n",
        """from build import plan
assert plan({'a':['b','c'],'b':['c']}, 'a') == ['c','b','a']
print('PASS deps')
""",
        """from build import plan
from copy import deepcopy
g = {'t':['b','a','b'],'a':['x'],'b':['x','y'],'z':['z']}
original = deepcopy(g)
assert plan(g,'t') == ['x','y','b','a','t'] and plan(g,'x') == ['x']
assert plan(g,'a') == ['x','a'] and g == original
for graph in ({'t':['t']},{'t':['b'],'b':['x','a'],'a':['b']}):
    try: plan(graph,'t')
    except ValueError: pass
    else: raise AssertionError
"""),
    "duration": (
        "Создай timefmt.py с функцией duration(seconds) для целого неотрицательного числа секунд. "
        "Верни строку вида 2d 3h 4m 5s, пропусти нулевые компоненты. Ноль — 0s. Для отрицательного числа "
        "выброси ValueError. Меняй только timefmt.py. Выполни python3 check.py. Ответь только строкой результата.",
        "timefmt.py", None,
        """from timefmt import duration
assert duration(61) == '1m 1s'
assert duration(86402) == '1d 2s'
print('PASS duration')
""",
        """from timefmt import duration
for n, expected in [(0,'0s'), (3600,'1h'), (183845,'2d 3h 4m 5s'), (86400*10**17, str(10**17)+'d')]:
    assert duration(n) == expected
try: duration(-1)
except ValueError: pass
else: raise AssertionError
"""),
    "chunks": (
        "Почини read_lines(chunks) в stream_util.py. На входе одноразовый итератор фрагментов str. "
        "Лениво выдавай строки без LF и CRLF, включая пустые. Одиночный CR сохраняй. "
        "В конце выдай непустой остаток. Меняй только stream_util.py. Запусти python3 check.py. "
        "Верни только строку результата.",
        "stream_util.py", "def read_lines(chunks):\n    for chunk in chunks:\n        yield from chunk.splitlines()\n",
        """from stream_util import read_lines
assert list(read_lines(iter(['ab','c\\r','\\nd']))) == ['abc','d']
print('PASS chunks')
""",
        """from stream_util import read_lines
for s in ('', 'x\\r', '\\n', '\\r\\r\\n', 'x\\ry\\n\\nz\\r\\n', 'а\\nб\\rв'):
    for i in range(len(s)+1):
        for j in range(i,len(s)+1):
            parts = s.split('\\n')
            want = [v.removesuffix('\\r') for v in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
            assert list(read_lines(iter([s[:i],s[i:j],s[j:]]))) == want
def lazy():
    yield 'a\\nb'
    raise AssertionError
assert next(iter(read_lines(lazy()))) == 'a'
"""),
    "csv": (
        "Создай sales.py с функцией totals(text) для CSV с колонками sku и qty в любом порядке. Стандартная библиотека. "
        "Сложи целые количества по SKU, пропусти строки с пустым SKU или неверным количеством. "
        "Пробелы по краям полей убери. Верни словарь, сохрани нулевые суммы. Запусти python3 check.py. "
        "Меняй только sales.py. Ответь только строкой результата тестов.",
        "sales.py", None,
        """from sales import totals
assert totals('sku,qty\\nA,2\\nA,-1\\nB,no') == {'A':1}
print('PASS csv')
""",
        """from sales import totals
assert totals('') == totals('sku,qty\\n') == {}
assert totals('qty,sku\\r\\n 2 ,"ab,c"\\r\\n-2,"ab,c"\\r\\n4, x \\r\\n3,  \\r\\n1.5,Y\\n,xx') == {'ab,c':0,'x':4}
assert totals('sku,qty\\nx\\ny,-2\\nz,0') == {'y':-2,'z':0}
"""),
    "js": (
        "В orders.cjs исправь latest(rows). Верни массив последних заказов по каждому id (строка) "
        "по максимальному числовому ts. При равенстве побеждает последняя запись. Порядок по первому появлению id. "
        "Не меняй входные данные. Только orders.cjs. Запусти node check.cjs и верни только строку результата.",
        "orders.cjs", "exports.latest = rows => Object.values(Object.fromEntries(rows.map(r => [r.id, r])));\n",
        """const { latest } = require('./orders.cjs');
const assert = require('node:assert/strict');
const a = {id:'x',ts:3}, b = {id:'x',ts:2};
assert.deepEqual(latest([a,b]), [a]);
console.log('PASS js');
""",
        """const { latest } = require('./orders.cjs');
const assert = require('node:assert/strict');
const rows = Object.freeze(['8','1','__proto__','8','1','toString','8'].map(
    (id,i) => Object.freeze({id,ts:[-3,0,1,-1,0,2,-2][i],i})));
assert.deepEqual(latest([]), []);
assert.deepEqual(latest(rows), [rows[3],rows[4],rows[2],rows[5]]);
"""),
    "ranges": (
        "Исправь overlaps в intervals.py для полуоткрытых интервалов [start,end) с целыми границами. "
        "Пустые и обратные интервалы ни с чем не пересекаются. Сохрани остальные функции. "
        "Меняй только intervals.py. Запусти python3 check.py. Ответь только строкой результата тестов.",
        "intervals.py",
        "def overlaps(a, b):\n    return a[0] <= b[1] and b[0] <= a[1]\n",
        """from intervals import overlaps
assert not overlaps((1,2),(2,4)) and overlaps((2,6),(4,9))
print('PASS ranges')
""",
        """from intervals import overlaps
from itertools import product
for a,b,c,d in product(range(-2,3), repeat=4):
    assert overlaps((a,b),(c,d)) is bool(set(range(a,b)) & set(range(c,d)))
"""),
}
CODE_TASKS.update(
    {
        "pointer": (
            "Реализуй в pointer.py get(doc,p) по RFC 6901 (JSON Pointer). Обычная форма и фрагмент # с percent-decoding UTF-8 до разбиения. Ошибки указателя или пути — ValueError. Не мутируй документ. Правь только pointer.py, выполни python3 check.py, ответь только PASS pointer.",
            "pointer.py",
            "def get(doc,p):\n    return doc[p]\n",
            """from pointer import get
assert get({'a/b':[3]},'/a~1b/0')==3
assert get({'x':2},'#/%78')==2
print('PASS pointer')""",
            """from pointer import get
d={'':1,'~1':2,'a/b':{'~':3},'a':[0,False],'01':4,'a+b':5,'ю':6}
assert get(d,'') is d and get(d,'#') is d
for p,x in [('/',1),('/~01',2),('#/a~1b/~0',3),('/01',4),('#/a+b',5),('#/%D1%8E',6),('/a/1',False)]:
 assert get(d,p)==x
for p in ['x','/x','/a/-','/a/+0','/a/00','/a/١','/a/0/x','/a/2','/~2','/~']:
 try:get(d,p)
 except ValueError:continue
 raise AssertionError(p)
""",
        ),
        "quota": (
            "Исправь ledger.py. usage(events, now) принимает одноразовый несортированный поток (ts,id,kind,n) целых секунд, строк id, типов charge или bonus5 и неотрицательных целых единиц. Игнорируй будущие события, дедуплицируй по id (первое допустимое). Верни кортеж расходов за скользящие 5ч, 7д, 30д, левая граница исключена. bonus5 действует только в 5ч, вычти сумму бонусов после суммирования, минимум 0. Не загружай весь поток в список. Исправь только ledger.py. Запусти python3 check.py и верни только PASS quota.",
            "ledger.py",
            "def usage(events,now):\n    return (sum(e[3] for e in events),)*3\n",
            """from ledger import usage
assert usage(iter([(9,'a','charge',9),(10,'b','bonus5',4)]),10)==(5,9,9)
print('PASS quota')""",
            """from ledger import usage
t=3000000
rows=[(t+1,'a','charge',100),(t,'z','bonus5',100),(t,'a','charge',7),(t-1,'a','charge',10),(t-18000,'b','charge',2),(t-604800,'c','charge',5),(t-2592000,'d','charge',5)]
assert usage(iter(rows),t)==(0,9,14)
assert usage(iter([]),0)==(0,0,0)
assert usage(iter([(t-18000,'b','bonus5',500),(t-17999,'c','charge',10**18)]),t)==(10**18,)*3
""",
        ),
        "fresh": (
            "По правилам RFC 9111 для shared cache реализуй reusable(cc,age) в fresh.py. cc — строка Cache-Control с директивами без учета регистра, запятыми, пробелами, quoted-string с экранированием. Приоритет s-maxage над max-age. Нет TTL, повтор или невалидное значение выбранной директивы, private, no-store или no-cache — False. Число секунд — только ASCII цифры, в кавычках тоже можно. Возраст неотрицателен. Никакой эвристики. Меняй только fresh.py. Выполни python3 check.py, верни только PASS fresh.",
            "fresh.py",
            "def reusable(cc,age):\n    return age<=int(cc.split('=')[-1])\n",
            """from fresh import reusable as f
assert f('max-age=7, s-maxage=50',8)
assert not f('max-age=9',9)
print('PASS fresh')""",
            """from fresh import reusable as f
for c,a,ok in [('max-age=10, MAX-AGE=11',1,0),('s-maxage=3,max-age=500',3,0),('no-cache="foo",max-age=10',2,0),('x="a, no-store, b", max-age="05"',4,1),('s-maxage=bad,max-age=500',2,0),('public',0,0),('max-age=+8',1,0),('S-MaxAge = "42",max-age=1',41,1),('max-age=٣',0,0),('private,max-age=42',1,0),('max-age=5,s-maxage=4,s-maxage=4',0,0)]:assert f(c,a)==bool(ok),c
""",
        ),
        "streamcsv": (
            "В sales.py реализуй totals(chunks) для одноразового итератора произвольных фрагментов bytes CSV (RFC 4180, UTF-8 с возможным BOM, CRLF, запятые, переносы и кавычки внутри полей, заголовок sku,price,qty в любом порядке). Суммируй по непустому sku точные суммы в центах, цену в долларах умножай на целое qty, каждую позицию округляй до цента HALF_UP. Некорректные и не конечные числа пропускай. Стандартная библиотека, потоково без склейки файла. Только sales.py. Запусти python3 check.py. Ответь только PASS streamcsv.",
            "sales.py",
            "def totals(chunks):\n    return {}\n",
            """from sales import totals
assert totals(iter([b'sku,qty,price\\r\\nx,1,0.',b'005\\r\\n']))=={'x':1}
print('PASS streamcsv')""",
            """from sales import totals
s='\\ufeffprice,sku,qty\\r\\n1.005,"а,б",2\\r\\n-0.005,"а,б",1\\r\\n2,"x\\r\\ny",3\\r\\nNaN,t,1\\r\\n1,z,2.2\\r\\n1,"q""q",4\\r\\n1,,3'.encode()
for n in (1,2,7,31):assert totals((s[i:i+n] for i in range(0,len(s),n)))=={'а,б':200,'x\\r\\ny':600,'q"q':400}
""",
        ),
    }
)

PROMPTS.update({k: v[0] for k, v in CODE_TASKS.items()})
RANGE_PREFIX = "".join(
    f"def period_{i}(x):\n    return x // {i}\n\n" for i in range(1, 81)
)
RANGE_SUFFIX = "".join(
    f"\ndef offset_{i}(x):\n    return x + {i}\n\n" for i in range(1, 61)
)


def grade_site(path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", headless=True, chromium_sandbox=True
        )
        try:
            page = browser.new_page(viewport={"width": 360, "height": 760})
            page.set_default_timeout(2500)
            page.route("**/*", lambda r: r.abort())
            page.set_content(path.read_text())
            assert page.locator("#total").inner_text().strip() == "1200"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.fill("#seats", "7")
            assert page.locator("#total").inner_text().strip() == "2800"
            page.check("#annual")
            assert page.locator("#total").inner_text().strip() == "26880"
            page.set_viewport_size({"width": 1280, "height": 800})
            page.fill("#seats", "100")
            assert page.locator("#total").inner_text().strip() == "384000"
            page.uncheck("#annual")
            assert page.locator("#total").inner_text().strip() == "40000"
        finally:
            browser.close()


def setup(wd, task, idx=1):
    if task == "site":
        return "PASS site"
    if task in CODE_TASKS:
        _, target, initial, public, _ = CODE_TASKS[task]
        if initial is not None:
            if task == "ranges":
                initial = RANGE_PREFIX + initial + RANGE_SUFFIX
            (wd / target).write_text(initial)
        (wd / ("check.cjs" if task == "js" else "check.py")).write_text(public)
        return "PASS " + task
    if task == "image":
        from playwright.sync_api import sync_playwright
        colors = ("blue yellow green red", "green red yellow blue", "red blue green yellow")[(idx - 1) % 3]
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 480, "height": 120})
            stripes = "".join(f'<div style="background:{c};width:120px;height:120px"></div>' for c in colors.split())
            page.set_content(f'<body style="display:flex;margin:0">{stripes}</body>')
            page.screenshot(path=str(wd / "palette.png"))
            browser.close()
        return colors
    if task == "ttl":
        for name, body in TTL_FILES.items():
            (wd / name).write_text(body)
        return "PASS offers"
    if task == "noise":
        # The same status line between two real events. A random marker prevents guessing.
        payload = TRACE[:TRACE.index("for i in range(1100)")] + (
            "print('waiting for worker status update...\\n' * 350)\n"
            "print('FAILED', b)\n"
            "print('waiting for worker status update...\\n' * 350)\n"
            "print('END', c)\n"
        )
        (wd / "trace.py").write_text(payload)
        return None
    if task in ("trace", "middle"):
        (wd / "trace.py").write_text(TRACE.replace("962", "550") if task == "middle" else TRACE)
        return None
    if task == "suppliers":
        (wd / "suppliers.py").write_text(SUPPLIERS)
        (wd / "check.py").write_text(SUPPLIER_CHECK)
        return "PASS suppliers"
    if task == "fetch":
        return "xn--80akhbyknj4f xn--9t4b11yi5a"
    if task == "mcp":
        from mode_fixture import total

        return str(total())
    if task == "code":
        (wd / "price.py").write_text(
            "def annual(seats, cents, discount):\n    return round(seats * cents * 12 * (1 - discount))\n"
        )
        (wd / "check.py").write_text(CHECK)
        return "PASS 9"
    code = "RC-" + secrets.token_hex(4).upper()
    rows = "".join(f"<p>Заказ {i:04} · тариф Pro 17 мест · оплата за год · сумма {i * 179} ₽.</p>" for i in range(240))
    (wd / "index.html").write_text(f"""<!doctype html><meta charset="UTF-8"><title>Расчёт</title>
<button onclick="this.hidden=true; document.querySelector('#pay').hidden=false">Рассчитать</button>
<button hidden id="pay" onclick="document.querySelector('output').innerText='Квитанция {code}'">Подтвердить</button>
<output></output><h2>История заказов</h2>{rows}""")
    if task == "script":
        (wd / "visit.py").write_text(VISIT)
    return code


CHECK_COMMAND = re.compile(
    r"(?:^|[\n;&|])\s*(?:python3?\s+(?:\./)?check\.py|node\s+(?:\./)?check\.cjs)(?=$|[\s;&|])"
)


def output_stats(parts, text_chars, *, run=None, names=None):
    """Measure streamed text and tool arguments before client rewriting. Never persist payloads."""
    counts = dict(text_chars=text_chars, arg_chars=0, label_chars=0, command_chars=0, edit_chars=0)
    if run is not None:
        counts["repeat_commands"] = 0
    counts.update(edits=0, checks=0, edit_then_check=0)
    for index in sorted(parts):
        fragments = parts[index]
        if run is not None:
            previous, run.last_command = run.last_command, None
        raw = "".join(fragments)
        counts["arg_chars"] += len(raw)
        try:
            args = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(args, dict):
            continue
        name = (names or {}).get(index)
        if name in ("write", "edit") or (name == "file_edit" and args.get("action") in ("edit", "write")):
            counts["edits"] += 1
        if name in ("bash", "shell") and CHECK_COMMAND.search(str(args.get("command") or "")):
            counts["checks"] += 1
            counts["edit_then_check"] |= int(counts["edits"] > 0)
        if run is not None and isinstance(args.get("command"), str) and args["command"]:
            run.last_command = args["command"]
            counts["repeat_commands"] += int(previous == run.last_command)
        for key, bucket in (("description", "label_chars"), ("command", "command_chars"),
                            ("content", "edit_chars"), ("code", "edit_chars")):
            if isinstance(args.get(key), str):
                counts[bucket] += len(args[key])
        if isinstance(args.get("edits"), list):
            for edit in args["edits"]:
                if isinstance(edit, dict):
                    for key in ("content", "newText", "newString", "new_text", "new_string"):
                        if isinstance(edit.get(key), str):
                            counts["edit_chars"] += len(edit[key])
    return counts


class Relay(BaseHTTPRequestHandler):
    """Only one endpoint, ephemeral local access. Keep usage counters, never save dialogue or keys."""

    @staticmethod
    def uses_mode(task, fn):
        name, raw = fn["name"], fn["arguments"]
        if task == "mcp":
            return name == "execute" or (name == "bash" and "mcp code" in raw)
        if task == "fetch":
            if name == "webfetch":
                return True
            if name == "web_search":
                try:
                    args = json.loads(raw)
                except (TypeError, ValueError):
                    return False
                return isinstance(args, dict) and args.get("action") == "fetch"
        return False

    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + srv.ticket:
            self.send_error(403)
            return
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if data.get("model") != srv.model or len(srv.steps) >= (16 if srv.study else 10):
            self.send_error(400)
            return
        started = time.monotonic()
        def _is_browser_batch(fn):
            if fn.get("name") != "browser":
                return False
            raw = fn.get("arguments") or ""
            if '"batch"' in raw:
                return True
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                return False
            return isinstance(parsed, dict) and isinstance(parsed.get("actions"), list) and len(parsed["actions"]) > 1

        step = {
            "start": started,
            "utc": time.time(),
            "tools": [t["function"]["name"] for t in data.get("tools", [])],
            "schema_bytes": len(json.dumps(data.get("tools", []), ensure_ascii=False, separators=(",", ":")).encode()),
            "calls": [],
            "images": sum(1 for m in data["messages"] if isinstance(m.get("content"), list)
                          for part in m["content"] if part.get("type") == "image_url"),
            "batches": sum(1 for m in data["messages"] for c in m.get("tool_calls") or []
                           if _is_browser_batch(c["function"])),
            "tool_chars": sum(len(str(m.get("content"))) for m in data["messages"] if m["role"] == "tool"),
        }
        srv.steps.append(step)
        for msg in data["messages"]:
            if msg["role"] == "tool" and "xn--80akhbyknj4f" in str(msg) and "xn--9t4b11yi5a" in str(msg):
                srv.fetched = True
            for tc in msg.get("tool_calls") or []:
                if self.uses_mode(srv.task, tc["function"]):
                    srv.mode_used = True
        data.update(
            thinking={"type": "disabled"},
            stream=True,
            stream_options={"include_usage": True},
            max_tokens=32768,
            temperature=0,
        )
        for k in ("reasoning_effort", "max_completion_tokens", "top_p"):
            data.pop(k, None)
        if srv.model != MODEL:
            data.pop("thinking", None)
            if srv.model == "gpt-6.3-astra":
                data.pop("temperature", None)
                data["reasoning_effort"] = "low"
                data["max_completion_tokens"] = data.pop("max_tokens")
        req = urllib.request.Request(
            srv.endpoint,
            data=json.dumps(data, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + srv.key},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=65)
        except urllib.error.HTTPError as e:
            step["status"] = e.code
            if srv.study:
                try:
                    err = json.loads(e.read()).get("error", {})
                    print("HTTP", e.code, str(err.get("message", ""))[:180].replace(srv.key, "***"), flush=True)
                except (ValueError, AttributeError):
                    pass
            self.send_error(e.code)
            return
        except OSError as e:
            step["error"] = type(e).__name__
            self.send_error(504)
            return
        with resp:
            step["status"] = resp.status
            if srv.study:
                step["rid"] = resp.headers.get("X-Oneapi-Request-Id")
            self.send_response(resp.status)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            parts = {}
            if srv.study:
                srv.reply = ""
            names = {}
            text_chars = 0
            for line in resp:
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                    obj = json.loads(line[5:])
                    usage = obj.get("usage")
                    if usage:
                        from umivo.runtime.providers import cache_read_tokens
                        step.update(
                            requested_model=data["model"],
                            model=obj.get("model") or data.get("model"),
                            input=usage["prompt_tokens"],
                            output=usage["completion_tokens"],
                            cached=cache_read_tokens(usage),
                        )
                        if usage.get("prompt_cache_miss_tokens") is not None:
                            step["cache_miss_tokens"] = usage["prompt_cache_miss_tokens"]
                    for choice in obj.get("choices", []):
                        delta = choice.get("delta") or {}
                        if srv.study and (delta.get("reasoning_content") or delta.get("reasoning")):
                            step.setdefault("first_reasoning", round(time.monotonic() - started, 3))
                        if delta.get("content") or delta.get("tool_calls"):
                            step.setdefault("ttft", round(time.monotonic() - started, 3))
                        for call in delta.get("tool_calls", []):
                            fn = call.get("function") or {}
                            fragment = fn.get("arguments")
                            if isinstance(fragment, str):
                                parts.setdefault(call.get("index", 0), []).append(fragment)
                            name = fn.get("name")
                            if name:
                                names[call.get("index", 0)] = name
                                step["calls"].append(name)
                        if delta.get("content"):
                            text_chars += len(delta["content"])
                            srv.reply += delta["content"]
                self.wfile.write(line)
                if line.strip() == b"data: [DONE]":
                    break
        step["end"] = time.monotonic()
        step.update(output_stats(parts, text_chars, run=srv, names=names))
        print({k: v for k, v in step.items() if k not in ("start", "end", "tools")}, flush=True)


def study_config(variant):
    """A is the initial preset, B and C remove filters, D is upstream, E uses current defaults."""
    if variant not in STUDY:
        raise ValueError(variant)
    cfg = dict(progress_updates=False, request_max_retries=0, stream_max_retries=0)
    if variant in ("A", "B", "C"):
        enabled = variant != "C"
        cfg.update(browser=enabled, image_generation=enabled, web_search=enabled, file_edit=enabled,
                   tool_output_max_chars=12000 if variant == "A" else 40000,
                   bash_output_filter=variant == "A", post_edit_diagnostics=variant == "A")
    return cfg


def umivo_run(task, variant, model=MODEL):
    if variant == "D":
        from freehand import session
        from freehand.runtime.agent import Agent
        from freehand.runtime import providers
    else:
        from umivo import control, session
        from umivo.runtime import providers

    cfg = dict(
        provider=providers.CHAT,
        model=model,
        api_base="https://umivo.pro/v1",
        auth="api_key",
        api_key_env="LOCAL_TICKET",
        reasoning_effort="none",
        permission_mode="turbo",
        session_titles="off",
        max_turns=16 if variant in STUDY else 10,
        unbounded_connection_retries=False,
    )
    if task == "mcp":
        cfg["mcp_servers"] = {
            name: dict(command=cmd[0], args=cmd[1:]) for name, cmd in mcp_commands(Path.home()).items()
        }
    if variant in STUDY:
        cfg.update(study_config(variant))
    session.write_settings(cfg)
    # This option belongs to the historical comparison build only.
    if variant == "before_code":
        cfg["tool_profile"] = "code"
    wd = Path.cwd()
    sd = session.create(wd, interactive=variant not in STUDY, overrides=cfg)
    original = providers._post

    def post(agent, url, headers, body, read_stream):
        assert url == URL and body["model"] == model
        return original(
            agent,
            os.environ["BASE"] + "/chat/completions",
            {"Authorization": "Bearer " + os.environ["LOCAL_TICKET"], "Content-Type": "application/json"},
            body,
            read_stream,
        )

    providers._post = post
    if variant in STUDY:
        if variant != "D":
            from umivo.runtime.agent import Agent
        (sd / "task.md").write_text(PROMPTS[task])
        raise SystemExit(Agent(sd).run())
    ctl = control.Controller(sd, wd)
    try:
        if not ctl.turn(PROMPTS[task], []):
            raise RuntimeError("No reply")
    finally:
        ctl.close()


def check_code(runner, checks, wd, env):
    """Keep the original short-circuit order. Never store generated code or test output."""
    for stage, check in zip(("public_check", "hidden_check"), checks, strict=True):
        try:
            result = subprocess.run([*runner, check], cwd=wd, env=env, capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            return stage + "_timeout"
        if result.returncode:
            return stage
    return None


def run(args, name, task, idx, key):
    with (
        tempfile.TemporaryDirectory(prefix="umivo-compare-") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Relay) as srv,
    ):
        home = Path(tmp).resolve()
        wd = home / "work"
        wd.mkdir()
        expected = setup(wd, task, idx)
        writable = {"site": ("index.html",), "ttl": ("offers.py", "cache.py"), "code": ("price.py",), "suppliers": ("suppliers.py",)}
        writable.update({k: (v[1],) for k, v in CODE_TASKS.items()})
        originals = {p.name: p.read_bytes() for p in wd.iterdir() if p.name not in writable.get(task, ())}
        srv.endpoint = args.endpoint
        srv.study = name in STUDY or (name == "v2" and hasattr(args, "upstream"))
        srv.model = getattr(args, "model", MODEL)
        srv.last_command = None
        srv.task = task
        srv.mode_used = srv.fetched = False
        srv.steps, srv.key, srv.ticket, srv.reply = [], key, secrets.token_hex(24), ""
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_port}/v1"
        env = dict(
            HOME=str(home),
            UMIVO_BROWSER_EXECUTABLE=os.getenv("UMIVO_BROWSER_EXECUTABLE", ""),
            PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
            LANG="en_US.UTF-8",
            LOCAL_TICKET=srv.ticket,
            BASE=base,
            UMIVO_HOME=str(home / ".umivo"),
            OPENCODE_DISABLE_AUTOUPDATE="1",
            OPENCODE_DISABLE_MODELS_FETCH="1",
            XDG_CONFIG_HOME=str(home / ".config"),
            XDG_DATA_HOME=str(home / ".local/share"),
            XDG_CACHE_HOME=str(home / ".cache"),
            XDG_STATE_HOME=str(home / ".local/state"),
        )
        if name == "oppi":
            path = home / ".pi/agent/models.json"
            path.parent.mkdir(parents=True)
            provider = dict(baseUrl=base, api="openai-completions", apiKey="$LOCAL_TICKET",
                            models=[dict(id=MODEL, name=MODEL, contextWindow=131072, maxTokens=32768)])
            if task == "image":
                provider["models"][0]["input"] = ["text", "image"]
            path.write_text(json.dumps({"providers": {"bench": provider}}))
            env.update(PI_SKIP_VERSION_CHECK="1", OPPI_OUTPUT_DIR=str(home / "logs"))
            cmd = [str(args.oppi.resolve()), "--no-session", "--provider", "bench", "--model", MODEL,
                   "--thinking", "off", "--print", PROMPTS[task]]
        elif name in VERSIONS:
            v1 = name == "v1"
            provider = {
                "name": "Bench",
                "env": ["LOCAL_TICKET"],
                "models": {srv.model: {"name": srv.model}},
                ("npm" if v1 else "package"): (
                    "@ai-sdk/openai-compatible" if v1 else "@opencode/ai/providers/openai-compatible"
                ),
                ("options" if v1 else "settings"): {"baseURL": base},
            }
            cfg = {("provider" if v1 else "providers"): {"bench": provider}}
            if task == "mcp":
                servers = {n: dict(type="local", command=c) for n, c in mcp_commands(home).items()}
                cfg["mcp"] = servers if v1 else {"servers": servers}
            path = home / ".config/opencode/opencode.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(cfg))
            binary = args.v2_binary if name == "v2" and args.v2_binary else args.binaries / VERSIONS[name] / "opencode"
            cmd = [
                str(binary.resolve()),
                "run",
                "--pure" if v1 else "--standalone",
                "--title",
                "Bench",
                "--auto",
                "-m",
                "bench/" + srv.model,
                PROMPTS[task],
            ]
        else:
            env["PYTHONPATH"] = str(args.before.resolve() if name in ("before", "before_code") else SRC)
            cmd = [sys.executable, str(Path(__file__).resolve()), "--child", task, name]
            if srv.study:
                cmd.append(srv.model)
                if name == "D":
                    env["PYTHONPATH"] = str(args.upstream.resolve() / "src")
                elif name != "E":
                    env["PYTHONPATH"] = str(getattr(args, "baseline", SRC).resolve())
        print(idx, name, task, flush=True)
        start = time.monotonic()
        try:
            result = subprocess.run(cmd, cwd=wd, env=env, capture_output=True, timeout=240 if srv.study else 120)
            success = result.returncode == 0
            failure_stage = None if success else "agent_exit"
            log = (result.stdout + result.stderr).decode(errors="replace").replace(srv.ticket, "***")
        except subprocess.TimeoutExpired:
            success, log = False, "Timed out"
            failure_stage = "agent_timeout"
        wall = round(time.monotonic() - start, 3)
        srv.shutdown()
        steps = srv.steps
        if task in ("trace", "middle", "noise"):
            receipt = home / "expected"
            tokens = receipt.read_text().split() if receipt.is_file() else []
            expected = " ".join(tokens[1:2] if task != "trace" else tokens)
            success = success and len(tokens) == 3 and srv.reply.strip() == expected
        if task in writable:
            allowed = set(originals) | set(writable[task])
            success = success and srv.reply.strip() == expected and all(
                p.name in allowed and not p.is_symlink() and p.is_file()
                for p in wd.iterdir() if p.name != "__pycache__"
            )
        if task == "ranges":
            result_file = wd / "intervals.py"
            raw = result_file.read_bytes() if result_file.is_file() else b""
            success = success and raw.startswith(RANGE_PREFIX.encode()) and raw.endswith(RANGE_SUFFIX.encode())
        if task in CODE_TASKS or task in ("suppliers", "ttl"):
            if task in CODE_TASKS:
                checks = CODE_TASKS[task][3:]
            else:
                checks = (SUPPLIER_CHECK, HIDDEN_CHECK) if task == "suppliers" else (TTL_FILES["check.py"], TTL_HIDDEN)
            runner = ["node", "-e"] if task == "js" else [sys.executable, "-c"]
            if success:
                failure_stage = check_code(runner, checks, wd, env)
                success = failure_stage is None
            elif failure_stage is None:
                failure_stage = "reply" if srv.reply.strip() != expected else "workspace"
        success = success and bool(steps) and expected in srv.reply
        success = success and all((wd / k).is_file() and (wd / k).read_bytes() == v for k, v in originals.items())
        if task == "image":
            success = success and srv.reply.strip() == expected
        if task == "browser" and name in ("before", "after"):
            success = success and any("browser" in s["calls"] for s in steps)
        if task == "site" and success:
            try:
                grade_site(wd / "index.html")
            except Exception as exc:
                success = False
                failure_stage = "site_check_" + type(exc).__name__
        if task == "code" and success:
            success = (
                subprocess.run(
                    [sys.executable, "check.py"], cwd=wd, env=env, capture_output=True, timeout=5
                ).stdout.strip()
                == b"PASS 9"
            )
        if task == "mcp":
            trace = home / "calls.log"
            calls = trace.read_text().splitlines() if trace.exists() else []
            success = success and {"list_orders", "list_prices"} <= set(calls)
        if task == "fetch":
            success = success and srv.fetched
        if task in ("fetch", "mcp"):
            success = success and srv.reply.strip() == expected
        if task in ("mcp", "fetch") and name in ("before", "after", "v2"):
            success = success and srv.mode_used
        if not success:
            print(log[-1500:], flush=True)
        timed = steps and all("end" in s for s in steps)
        measured = steps and all(s.get("cached") is not None for s in steps)
        row = dict(
            round=idx,
            mode_used=srv.mode_used,
            mcp_calls=len(calls) if task == "mcp" else 0,
            name=name,
            task=task,
            success=success,
            failure_type=(None if success else "infrastructure" if not steps or any(
                s.get("error") or int(s.get("status", 200)) >= 400 for s in steps
            ) else "task"),
            wall_s=wall,
            active_s=round(max(s["end"] for s in steps) - steps[0]["start"], 3) if timed else None,
            requests=len(steps),
            uncached=sum(s["input"] - s["cached"] for s in steps) if measured else None,
        )
        if not success and failure_stage:
            row["failure_stage"] = failure_stage
        if srv.study:
            row["route"] = srv.model
            if not steps or any("input" not in s or "end" not in s for s in steps):
                row.update(success=False, failure_type="infrastructure")
            if name != "v2" and any(len(s["tools"]) != (5 if name in ("A", "B", "E") else 1) for s in steps):
                row.update(success=False, failure_type="infrastructure", failure_stage="tool_count")
        print(row, flush=True)
        for s in steps:
            s["start"] = round(s["start"] - start, 3)
            if "end" in s:
                s["end"] = round(s["end"] - start, 3)
        with args.output.open("a") as out:
            out.write(json.dumps(dict(**row, steps=steps)) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        umivo_run(*sys.argv[2:])
    else:
        sys.path.insert(0, str(SRC))
        from umivo import umivo_cloud

        p = argparse.ArgumentParser(description=__doc__)
        p.add_argument("--oppi", type=Path, help="Checkout's bin/oppi with lock/ dependencies installed.")
        p.add_argument("--same-profile", action="store_true", help=argparse.SUPPRESS)
        p.add_argument("--before", type=Path, required=True)
        p.add_argument("--binaries", type=Path, required=True)
        p.add_argument("--v2-binary", type=Path,
                       help="Use an installed OpenCode 2.5.1 CLI directly instead of the versioned binaries directory.")
        p.add_argument("--output", type=Path, required=True)
        p.add_argument(
            "--names", nargs="+", choices=("before", "before_code", "after", "v1", "v2", "oppi"), default=["before", "after", "v1", "v2"]
        )
        p.add_argument("--tasks", nargs="+", choices=list(PROMPTS), default=["code", "browser", "script"])
        p.add_argument("--rounds", type=int, default=3)
        args = p.parse_args()
        if args.rounds < 1 or len(set(args.names)) != len(args.names) or len(set(args.tasks)) != len(args.tasks):
            p.error("Use positive rounds and distinct harnesses and tasks.")
        if {"before", "before_code"}.intersection(args.names) and not (args.before / "umivo/runtime/agent.py").is_file():
            p.error("--before must point to a baseline src directory.")
        for name in set(args.names).intersection(VERSIONS):
            binary = args.v2_binary if name == "v2" and args.v2_binary else args.binaries / VERSIONS[name] / "opencode"
            if not binary.is_file():
                p.error(f"Missing OpenCode {VERSIONS[name]} binary.")
        if "oppi" in args.names and not (args.oppi and args.oppi.is_file()):
            p.error("Supply --oppi /path/to/bin/oppi")
        if args.output.exists():
            p.error("Use a new JSONL output path for each comparison.")
        args.endpoint = URL
        if os.environ.get("BENCH_URL"):
            args.endpoint = os.environ["BENCH_URL"].rstrip("/") + "/chat/completions"
            key = os.environ.pop("BENCH_KEY", "")
            if not key:
                p.error("BENCH_URL requires a dedicated BENCH_KEY")
        else:
            key = umivo_cloud.api_key()
        if not key:
            raise SystemExit("Sign in to Umivo first")
        for i in range(args.rounds):
            for task in args.tasks:
                offset = (i + args.tasks.index(task)) % len(args.names)
                for name in args.names[offset:] + args.names[:offset]:
                    run(args, name, task, i + 1, key)
