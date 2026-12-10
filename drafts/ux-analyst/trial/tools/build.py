# -*- coding: utf-8 -*-
"""Builds the owner's before/after page (HTML next to the shots) and the two trial reports (Markdown) from gen/data.py."""
import glob, html, logging, os, sys
sys.path.insert(0, os.path.dirname(__file__)); import data
# ---- parameters ----
NOTES = os.environ.get("UX_NOTES", "./ux-out")
PAGE = os.path.join(NOTES, "agent-team-ux-аналитик-до-после-2026-11-29.html")
TRIAL = os.environ.get("UX_TRIAL", os.path.join(os.path.dirname(__file__), ".."))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"); log = logging.getLogger("build")
e = html.escape
def shot(pid, kind):
    f = sorted(glob.glob(os.path.join(NOTES, data.SHOTS, f"ba-{pid}-*{kind}-*.png")))
    if not f: log.error("no shot %s %s", pid, kind); return ""
    return data.SHOTS + "/" + os.path.basename(f[0])
def stats(P):
    w = [(g[0], g[3] * g[4], g[5]) for g in P["goals"]]; tot = sum(x for _, x, _ in w); ev = [(x, s) for _, x, s in w if s is not None]
    return dict(tot=tot, evw=round(100 * sum(x for x, _ in ev) / tot), score=round(100 * sum(x * s for x, s in ev) / (4 * sum(x for x, _ in ev))), low=[g for g in P["goals"] if g[5] is not None and g[5] <= 2])
def recs(P): return sorted(P["recs"], key=lambda r: -r[3] * r[4] / r[5])
CSS = """:root{--bg:#f6f5f1;--card:#fff;--ink:#1c1d1f;--mut:#5d6066;--line:#dcdad3;--acc:#0f5c44;--warn:#9a3412;--ok:#166534}
@media(prefers-color-scheme:dark){:root{--bg:#15161a;--card:#1e2026;--ink:#ecebe6;--mut:#a3a6ad;--line:#33363d;--acc:#6fd3ad;--warn:#fdba74;--ok:#86efac}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:1500px;margin:0 auto;padding:28px 20px 80px}h1{font-size:30px;line-height:1.2;margin:0 0 8px}h2{font-size:24px;margin:48px 0 10px;padding-top:16px;border-top:2px solid var(--ink)}h3{font-size:18px;margin:28px 0 8px}
p{margin:8px 0;max-width:900px}.lead{font-size:18px}.mut{color:var(--mut)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin:14px 0}
table{border-collapse:collapse;width:100%;font-size:14.5px;background:var(--card)}th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}th{font-size:12.5px;text-transform:uppercase;letter-spacing:.03em;color:var(--mut)}
td.n{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}.tw{overflow-x:auto}
.s{display:inline-block;min-width:26px;text-align:center;font-weight:700;border-radius:6px;padding:1px 6px;border:1px solid currentColor}.s4,.s3{color:var(--ok)}.s2,.s1,.s0{color:var(--warn)}.sn{color:var(--mut)}
.pair{margin:22px 0 34px}.pair h4{margin:0 0 6px;font-size:17px}.imgs{display:grid;grid-template-columns:1fr 1fr;gap:12px;align-items:start}.imgs.ph{grid-template-columns:320px 320px}
figure{margin:0}figure img{width:100%;height:auto;display:block;border:1px solid var(--line);border-radius:8px}figcaption{font-size:12.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-bottom:5px}
.b figcaption{color:var(--warn)}.a figcaption{color:var(--ok)}dl.cap{display:grid;grid-template-columns:130px 1fr;gap:4px 12px;margin:10px 0 0;font-size:15px;max-width:1000px}dl.cap dt{color:var(--mut)}dl.cap dd{margin:0}
ol.top li{margin:6px 0}nav.toc a{color:var(--acc);margin-right:14px}a{color:var(--acc)}
@media(max-width:800px){.imgs,.imgs.ph{grid-template-columns:1fr}dl.cap{grid-template-columns:1fr}}"""
def product_html(P):
    st = stats(P); o = [f'<h2 id="{P["key"]}">{e(P["name"])}</h2>', f'<p class="mut">{e(P["url"])}. {e(P["how"])}</p>']
    o.append(f'<div class="card"><b>Взвешенная оценка: {st["score"]} % </b> (пройдено {st["evw"]} % веса целей). Целей с оценкой 2 и ниже: {len(st["low"])} — ' + "; ".join(f'«{e(g[1].lower())}»' for g in st["low"]) + ". Число годится только для сравнения прогонов одного продукта с тем же списком целей.</div>")
    o.append('<h3>Цели с весами и оценка</h3><p class="mut">Вес = частота (1–5) × важность (1–3). Все веса — предположения оператора в роли PO: данных о поведении роль не получала. Шкала: ' + e(data.SCALE) + '.</p><div class="tw"><table><tr><th>Цель пользователя</th><th>Кто и откуда</th><th>Частота</th><th>Важность</th><th>Вес</th><th>Оценка</th><th>Почему</th></tr>')
    for g in sorted(P["goals"], key=lambda g: -g[3] * g[4]):
        s = g[5]; o.append(f'<tr><td><b>{e(g[1])}</b></td><td>{e(g[2])}</td><td class="n">{g[3]}</td><td class="n">{g[4]}</td><td class="n">{g[3]*g[4]}</td><td class="n"><span class="s s{"n" if s is None else s}">{"—" if s is None else s}</span></td><td>{e(g[6])}</td></tr>')
    o.append("</table></div>")
    o.append('<h3>Первые пять рекомендаций</h3><p class="mut">Порядок: сумма весов задетых целей × тяжесть (1–4) ÷ класс цены (1 — текст, 2 — один элемент, 3 — порядок шагов, 5 — новая функция). Класс цены — прикидка без чтения кода.</p><div class="tw"><table><tr><th>#</th><th>Что изменить</th><th>Зачем (цели)</th><th>Вес × тяжесть ÷ цена</th><th>Кому</th><th>Как проверить</th></tr>')
    for i, r in enumerate(recs(P)[:5], 1):
        o.append(f'<tr><td class="n">{i}</td><td><b>{e(r[0])}.</b> {e(r[1])}</td><td>{e(r[2])}</td><td class="n">{r[3]} × {r[4]} ÷ {r[5]} = <b>{r[3]*r[4]/r[5]:g}</b></td><td>{e(r[6])}</td><td>{e(r[7])}</td></tr>')
    o.append("</table></div>")
    rest = recs(P)[5:]
    if rest: o.append('<p class="mut">Дальше по порядку: ' + "; ".join(f"{e(r[0].lower())} ({r[3]*r[4]/r[5]:g})" for r in rest) + ".</p>")
    o.append('<h3>Где цели конфликтуют</h3><div class="tw"><table><tr><th>Что</th><th>Цели</th><th>Что происходит</th><th>Как разрешить</th></tr>' + "".join(f"<tr><td><b>{e(c[0])}</b></td><td>{e(c[1])}</td><td>{e(c[2])}</td><td>{e(c[3])}</td></tr>" for c in P["conflicts"]) + "</table></div>")
    o.append(f'<h3>До и после: {len(P["pairs"])} экранов</h3><p class="mut">Слева настоящий снимок. Справа макет: та же живая страница, открытая в безоконном браузере, в копии которой локально поправлена разметка. Сайт и репозиторий не менялись. Стили — самого продукта.</p>')
    for p in P["pairs"]:
        ph = " ph" if p[0] == "hF" else ""
        o.append(f'<div class="pair"><h4>{e(p[1])}</h4><div class="imgs{ph}"><figure class="b"><figcaption>До — настоящий снимок</figcaption><a href="{shot(p[0],"before")}"><img loading="lazy" src="{shot(p[0],"before")}" alt="До"></a></figure><figure class="a"><figcaption>После — макет</figcaption><a href="{shot(p[0],"after")}"><img loading="lazy" src="{shot(p[0],"after")}" alt="После"></a></figure></div><dl class="cap"><dt>Что мешало</dt><dd>{e(p[2])}</dd><dt>Что изменено</dt><dd>{e(p[3])}</dd><dt>Какого эффекта ждём</dt><dd>{e(p[4])}</dd></dl></div>')
    o.append('<h3>Поломки, встреченные по дороге (тестировщику)</h3><ul>' + "".join(f"<li>{e(d)}</li>" for d in P["defects"]) + "</ul>")
    o.append('<h3>Что не оценено</h3><div class="tw"><table><tr><th>Что</th><th>Почему</th></tr>' + "".join(f"<tr><td><b>{e(a)}</b></td><td>{e(b)}</td></tr>" for a, b in P["not_eval"]) + "</table></div>")
    return "\n".join(o)
HEAD = """<h1>Роль «аналитик UX»: обкатка на двух продуктах, до и после</h1>
<p class="lead">Роль сыграна оператором по черновику карточки, без диспетчера, 29.11.2026. На обоих продуктах главный путь работает, а мешают одни и те же три вещи: ответ или подтверждение оказывается под краем окна, одно действие названо разными словами, следующий шаг не подсказан там, где человек стоит.</p>
<p>Большинство правок — подпись или место одного элемента. Перекладки работающих экранов нет ни в одном макете; новая функция предложена дважды и помечена.</p>
<nav class="toc"><a href="#game">Clankodrome</a><a href="#htl">Hit the Line</a><a href="#human">Что роль не увидела бы без человека</a></nav>
<div class="card"><b>Как читать.</b> По каждому продукту: цели с весами и оценкой → первые пять рекомендаций → конфликты целей → пары «до-после» → поломки → непроверенное. Снимок открывается в полный размер по нажатию.</div>"""
TAIL = """<h2 id="human">Что роль не увидела бы без человека и где я не уверен</h2>
<ul>
<li><b>Веса целей — мои предположения.</b> Порядок рекомендаций зависит от них напрямую. Если «сразиться с друзьями» важнее, чем я поставил, правки комнаты и «Challenge a friend» поднимаются выше экрана результата. Нужны доли целей от аналитика.</li>
<li><b>Бой.</b> Роль не чувствует управление, темп и удовольствие. Она видит только путь до боя и после него. Вопрос «почему новичка убивают за шесть секунд» — тестировщику-человеку и геймдизайнеру.</li>
<li><b>Модель — слишком хороший пользователь.</b> Я находил кнопки по разметке, а не глазами, и не уставал. Там, где я поставил 4, живой новичок может споткнуться. Оценки 2 и 3 надёжнее четвёрок: они опираются на замеры (координата под краем окна, одинаковая ссылка, число экранов прокрутки).</li>
<li><b>Один проход вместо трёх.</b> Исследование советует три независимых прохода на цель и медиану. Здесь проход один, поэтому тяжесть находок — оценка одного наблюдателя.</li>
<li><b>Что важно владельцу.</b> Фото стадионов и гербы стоят на сайте намеренно. Роль предлагает поставить ответ выше фото, но не знает, ради чего фото стоит первым. Это решение не роли.</li>
<li><b>Поиск.</b> Для Hit the Line главный вход — выдача Google. Роль её не видела: какая страница и какой заголовок приводят человека, неизвестно.</li>
<li><b>Макеты проверены на одном размере</b> (1280×720; телефон — одна пара). Как правки ведут себя на других ширинах и с длинными названиями команд, не проверено.</li>
<li><b>Содержание двух макетов условное:</b> строка «What happened» на экране результата и стадион в шапке страницы матча. Это показано как место для функции, а не готовый текст.</li>
<li><b>Цена правок</b> поставлена на глаз, без чтения кода. Разработчик может сказать, что «один элемент» на деле — новое состояние.</li>
</ul>
<p class="mut">Снимки пути (не только пары) лежат рядом, в каталоге ux-analyst-2026-11-29/shots. Черновик роли и отчёты обкатки — в ветке claude/ux-analyst-role-2b50ad репозитория OOuph/agent-team, каталог drafts/ux-analyst.</p>"""
def page():
    body = HEAD + product_html(data.GAME) + product_html(data.HTL) + TAIL
    doc = f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Аналитик UX: до и после</title><style>{CSS}</style></head><body><main>{body}</main></body></html>'
    open(PAGE, "w", encoding="utf-8").write(doc); log.info("page written: %s (%d bytes)", PAGE, len(doc))
def md(P):
    st = stats(P); o = [f"# Обкатка роли «аналитик UX»: {P['name']}", "", f"Дата: 29.11.2026. Роль сыграна оператором по черновику `role/ux-analyst.md`, без диспетчера. {P['url']}.", "", P["how"], "", f"**Взвешенная оценка: {st['score']} %**, пройдено {st['evw']} % веса целей. Число сравнимо только между прогонами этого продукта с этим списком целей.", "", "## Цели с весами и оценка", "", "Вес = частота (1–5) × важность (1–3). Все веса — предположения оператора в роли PO (`weight_source: assumed`).", "", f"Шкала: {data.SCALE}.", "", "| id | Цель | Кто и откуда | Ч | В | Вес | Оценка | Почему |", "|---|---|---|---|---|---|---|---|"]
    for g in sorted(P["goals"], key=lambda g: -g[3] * g[4]): o.append(f"| `{g[0]}` | {g[1]} | {g[2]} | {g[3]} | {g[4]} | {g[3]*g[4]} | {'не оценено' if g[5] is None else g[5]} | {g[6]} |")
    o += ["", "## Рекомендации", "", "Порядок: сумма весов задетых целей × тяжесть ÷ класс цены. Класс цены — прикидка без чтения кода.", "", "| # | Что изменить | Цели | Вес | Тяж. | Цена | Приоритет | Кому | Как проверить | Пара |", "|---|---|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(recs(P), 1): o.append(f"| {i} | **{r[0]}.** {r[1]} | {r[2]} | {r[3]} | {r[4]} | {r[5]} | {r[3]*r[4]/r[5]:g} | {r[6]} | {r[7]} | {('`ba-' + r[8] + '-*`') if r[8] else '—'} |")
    o += ["", "## Конфликты целей", "", "| Что | Цели | Что происходит | Как разрешить |", "|---|---|---|---|"] + [f"| {c[0]} | {c[1]} | {c[2]} | {c[3]} |" for c in P["conflicts"]]
    o += ["", "## Пары «до-после»", "", "Снимки лежат в общей папке заметок, каталог `ux-analyst-2026-11-29/shots`; «после» — живая страница с локальной правкой разметки в браузере.", "", "| Файлы | Цель | Что мешало | Что изменено | Ожидаемый эффект |", "|---|---|---|---|---|"] + [f"| `ba-{p[0]}-*` | {p[1]} | {p[2]} | {p[3]} | {p[4]} |" for p in P["pairs"]]
    o += ["", "## Поломки для тестировщика", ""] + [f"- {d}" for d in P["defects"]] + ["", "## Не оценено", "", "| Что | Почему |", "|---|---|"] + [f"| {a} | {b} |" for a, b in P["not_eval"]] + [""]
    os.makedirs(TRIAL, exist_ok=True); fn = os.path.join(TRIAL, {"game": "clankodrome.md", "htl": "hittheline.md"}[P["key"]]); open(fn, "w", encoding="utf-8").write("\n".join(o)); log.info("report written: %s", fn)
if __name__ == "__main__":
    page(); md(data.GAME); md(data.HTL)
