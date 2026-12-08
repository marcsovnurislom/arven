"""The lab's HTML report (self-contained, Russian): the funnel, what is incubating, the near misses and the totals."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from typing import Any

from arven.lab.ledger import Ledger

STATUS_RU = {"RUNNING": "идёт", "SUPPORTED": "ПОДТВЕРЖДЕНА", "RETIRED": "снята", "ORPHAN": "нет в списке"}


def _d(ms: int | None) -> str:
    return "-" if ms is None else datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M")


def _r(x: float | None, digits: int = 3) -> str:
    return "-" if x is None else f"{x:+.{digits}f}"


PERIOD_COLORS = ("#64748b", "#3b5bdb", "#0f7b3f", "#999")
STAGE_RU = {"registered": "поставлена на живую проверку", "verdict": "вердикт живой проверки", "watch": "в листе наблюдения",
            "watch_verdict": "вердикт листа наблюдения", "P": "предыстория 2017-2019", "B": "валидация"}


def _spark(curve: list[list[float]], w: int = 300, h: int = 70) -> str:
    """A small inline SVG of cumulative R; grey = development, blue = validation, green = forward (after the gap)."""
    if len(curve) < 2:
        return "<span class='muted'>нет сделок</span>"
    ys = [c[1] for c in curve]
    lo, hi = min(min(ys), 0.0), max(max(ys), 0.0)
    span = hi - lo or 1.0
    n = len(curve)

    def pt(i: int) -> str:
        return f"{i / (n - 1) * (w - 4) + 2:.1f},{h - 2 - (curve[i][1] - lo) / span * (h - 4):.1f}"

    segs, cur = [], [0]
    for i in range(1, n):
        if curve[i][2] != curve[cur[-1]][2]:
            segs.append(cur)
            cur = [i - 1]
        cur.append(i)
    segs.append(cur)
    zero = h - 2 - (0 - lo) / span * (h - 4)
    lines = "".join(f"<polyline fill='none' stroke='{PERIOD_COLORS[int(curve[seg[-1]][2])]}' stroke-width='1.6' "
                    f"points='{' '.join(pt(i) for i in seg)}'/>" for seg in segs)
    return (f"<svg width='{w}' height='{h}' viewBox='0 0 {w} {h}' role='img' aria-label='накопленный R'>"
            f"<line x1='0' x2='{w}' y1='{zero:.1f}' y2='{zero:.1f}' stroke='#d0d4da' stroke-dasharray='3 3'/>{lines}</svg>"
            f"<div class='muted' style='font-size:12px'>итого {ys[-1]:+.1f} R</div>")


def _table(head: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "<p class='muted'>пусто</p>"
    th = "".join(f"<th>{html.escape(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def render(summary: dict[str, Any], ledger: Ledger, now_ms: int, data_info: dict[str, Any]) -> str:
    ev = ledger.events
    last_a = {e["id"]: e for e in ev if e["stage"] == "A"}
    all_b = [e for e in ev if e["stage"] == "B"]
    all_c = [e for e in ev if e["stage"] == "C"]
    a_pass = [e for e in last_a.values() if e["result"]["pass"]]
    b_pass = [e for e in all_b if e["result"]["pass"]]
    near = sorted(last_a.values(), key=lambda e: e["result"]["p"])[:15]
    special = [e for e in last_a.values() if e["source"] not in ("g1", "entries")]
    entry_best = sorted((e for e in last_a.values() if e["source"] == "entries"), key=lambda e: e["result"]["p"])[:15]
    entry_rows = [[html.escape(e["describe"]), str(e["result"]["n"]), _r(e["result"]["mean_r"]), f"{e['result']['p']:.2g}",
                   "да" if e["result"]["pass"] else "нет", "-" if ledger.last(e["id"], "B") is None else
                   ("да" if ledger.last(e["id"], "B")["result"]["pass"] else "нет")] for e in entry_best]

    inc_rows = []
    for x in summary["incubating"]:
        cls = {"SUPPORTED": "good", "RETIRED": "bad"}.get(x.get("status", ""), "")
        inc_rows.append([html.escape(x["describe"]), _d(x["registered_ms"]), str(x.get("n", 0)), _r(x.get("mean_r")),
                         _r(x.get("lower_bound")), f"<b class='{cls}'>{STATUS_RU.get(x.get('status', ''), x.get('status', ''))}</b>"
                         + (f"<div class='muted'>{html.escape(x['reason'])}</div>" if x.get("reason") else ""),
                         _spark(x.get("curve") or [])])
    near_rows = [[html.escape(e["describe"]), str(e["result"]["n"]), _r(e["result"]["mean_r"]), _r(e["result"]["rest_mean_r"]),
                  f"{e['result']['p']:.2g}", f"{e['result']['threshold']:.2g}", "да" if e["result"]["pass"] else "нет"] for e in near]
    b_rows = [[html.escape(e["describe"]), str(e["result"]["n"]), _r(e["result"]["mean_r"]), _r(e["result"]["stress_mean_r"]),
               _r(e["result"]["control_p95"]), _r(e["result"]["scope_mean_r"]), "да" if e["result"]["pass"] else "нет"] for e in all_b]
    c_rows = [[html.escape(e["describe"]), str(e["result"]["n"]), _r(e["result"]["mean_r"]), "да" if e["result"]["pass"] else "нет"]
              for e in all_c]
    sp_rows = []
    for e in special:
        b = ledger.last(e["id"], "B")
        sp_rows.append([html.escape(e["describe"]), html.escape(e["source"]), str(e["result"]["n"]), _r(e["result"]["mean_r"]),
                        _r(e["result"]["scope_mean_r"]), f"{e['result']['p']:.2g}", "да" if e["result"]["pass"] else "нет",
                        "-" if b is None else ("да" if b["result"]["pass"] else "нет")])
    watch_rows = []
    for x in summary.get("watching", []):
        cls = {"SUPPORTED": "good", "RETIRED": "bad"}.get(x.get("status", ""), "")
        watch_rows.append([html.escape(x["describe"]), _d(x["watched_ms"]), str(x.get("n", 0)), _r(x.get("mean_r")),
                           _r(x.get("lower_bound")), f"<b class='{cls}'>{STATUS_RU.get(x.get('status', ''), x.get('status', ''))}</b>"
                           + (f"<div class='muted'>{html.escape(x['reason'])}</div>" if x.get("reason") else ""),
                           _spark(x.get("curve") or [])])
    pre_rows = [[html.escape(x["describe"]), str(x["n"]), _r(x.get("mean_r")), _r(x.get("total_r"), 1),
                 "-" if x.get("p") is None else f"{x['p']:.2g}", _r(x.get("control_p95")),
                 {"pass": "<b class='good'>пройдена</b>", "fail": "<b class='bad'>провал - снята</b>", "few": "мало сделок"}[x["status"]]]
                for x in summary.get("prehistory", [])]
    change_rows = [[STAGE_RU.get(x["stage"], x["stage"]), html.escape(x["describe"]),
                    html.escape(str(x["result"].get("status", "пройдена" if x["result"].get("pass") else
                                                    ("не пройдена" if "pass" in x["result"] else ""))))]
                   for x in summary.get("changes", [])]
    prim = sorted((e for e in last_a.values() if e.get("budget") == "primary"), key=lambda e: e["result"]["p"])
    prim_rows = []
    for e in prim:
        b = ledger.last(e["id"], "B")
        prim_rows.append([html.escape(e["describe"]), str(e["result"]["n"]), _r(e["result"]["mean_r"]), f"{e['result']['p']:.2g}",
                          f"{e['result']['threshold']:.2g}", "да" if e["result"]["pass"] else "нет",
                          "-" if b is None else f"{'да' if b['result']['pass'] else 'нет'} ({_r(b['result']['mean_r'])} R, контроль {_r(b['result']['control_p95'])})"])
    c = summary["counts"]
    rows = summary["rows"]
    fresh = "".join(f"<li>{html.escape(k)}: {html.escape(str(v))}</li>" for k, v in data_info.items())
    verdict = ("Пока ни одна гипотеза не прошла все ступени. Это честный результат: в признаках, известных в момент сетапа, "
               "не найдено устойчивого способа отделить хорошие сделки S7 от плохих." if not summary["incubating"] else
               f"На живой проверке {len(summary['incubating'])} гипотез(ы). Вердикт выносится только по сделкам после регистрации.")
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>ARVEN Lab - отчёт</title>
<style>
body{{font:15px/1.5 system-ui,Segoe UI,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}}
main{{max-width:1180px;margin:0 auto;padding:28px 24px 60px}}
h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:19px;margin:34px 0 10px}}
.muted{{color:#6b7280}} .cards{{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}}
.card{{background:#fff;border:1px solid #e3e6eb;border-radius:10px;padding:12px 16px;min-width:150px}}
.card b{{display:block;font-size:24px}} .card span{{color:#6b7280;font-size:13px}}
table{{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e3e6eb;border-radius:8px;font-size:13.5px}}
th,td{{padding:7px 10px;border-bottom:1px solid #eef0f3;text-align:left;vertical-align:top}}
th{{background:#f0f2f5;font-weight:600}} .good{{color:#0f7b3f}} .bad{{color:#b42318}}
svg{{display:block}} .box{{background:#fff;border-left:4px solid #3b5bdb;padding:12px 16px;border-radius:6px;margin:16px 0}}
</style></head><body><main>
<h1>ARVEN Lab — исследовательская фабрика</h1>
<div class="muted">Прогон {_d(now_ms)} UTC · правила: docs/stage_lab.md · журнал: data/lab/ledger.jsonl</div>
<div class="box">{verdict}</div>
<h2>Что изменилось за этот прогон</h2>
{_table(["Событие", "Гипотеза", "Итог"], change_rows)}
<div class="cards">
<div class="card"><b>{summary['m_total']}</b><span>гипотез проверено всего (M)</span></div>
<div class="card"><b>{len(a_pass)}</b><span>прошли разработку (A)</span></div>
<div class="card"><b>{len(b_pass)}</b><span>прошли валидацию (B)</span></div>
<div class="card"><b>{summary['k_total']}</b><span>на живой проверке, всего (K)</span></div>
<div class="card"><b>{c['new']}</b><span>новых в этом прогоне</span></div>
</div>
<p class="muted">Сделок S7 в базе: разработка {rows['development']}, валидация {rows['validation']}, живой период {rows['forward']}.
Порог значимости на разработке: 0.05 / M = {0.05 / max(1, summary['m_total']):.2g}. Закрытый тест не используется.</p>
<h2>Живая проверка (инкубация)</h2>
<p class="muted">Считаются только сделки, появившиеся после регистрации гипотезы. Подтверждение: ≥ 60 сделок и нижняя граница
среднего R &gt; 0 на уровне 0.05 / K.</p>
{_table(["Гипотеза", "Зарегистрирована", "Сделок", "Средний R", "Нижняя граница", "Статус", "Накопленный R: разработка / валидация / живой"], inc_rows)}
<h2>Лист наблюдения</h2>
<p class="muted">Ближайшие к проходу гипотезы и самообучающаяся модель: проверяются только на сделках после постановки в лист,
по тем же строгим правилам (уровень 0.05 / {summary.get('k_watch', 0)}). Живые сигналы не меняют.</p>
{_table(["Гипотеза", "В листе с", "Сделок", "Средний R", "Нижняя граница", "Статус", "Накопленный R"], watch_rows)}
<h2>Нетронутая предыстория 2017-2019 (ступень P)</h2>
<p class="muted">Спот Binance до 2020 года - период, который проект не видел никогда (внутри медвежий 2018). Средний R &le; 0
при &ge; 30 сделках снимает гипотезу.</p>
{_table(["Гипотеза", "Сделок", "Средний R", "Итого R", "p (по неделям)", "Случайный p95", "Итог"], pre_rows)}
<h2>Основные гипотезы (с экономическим обоснованием, свой бюджет: M = {summary.get('m_primary', 0)})</h2>
{_table(["Гипотеза", "Сделок (разр.)", "Средний R", "p", "Порог", "A", "B"], prim_rows)}
<h2>Самообучающаяся модель и предложения</h2>
{_table(["Гипотеза", "Источник", "Взято (разр.)", "Средний R", "Все сделки", "p", "A", "B"], sp_rows)}
<h2>Новые семейства входов (15 лучших по p на разработке)</h2>
<p class="muted">Свои сделки, вход по открытию следующего часа, выход по времени; R = ATR(14) часа сигнала; издержки профиля
рынка и финансирование. p считается по неделям: сделки одной недели на разных рынках - не независимые доказательства.</p>
{_table(["Гипотеза", "Сделок (разр.)", "Средний R", "p", "A", "B"], entry_rows)}
<h2>Валидация (ступень B) — все попытки</h2>
{_table(["Гипотеза", "Сделок", "Средний R", "Со стрессом", "Случайный p95", "Все сделки", "Прошла"], b_rows)}
<h2>Уже виденный живой период (ступень C)</h2>
{_table(["Гипотеза", "Сделок", "Средний R", "Прошла"], c_rows)}
<h2>Ближе всего к проходу на разработке (15 лучших по p)</h2>
{_table(["Гипотеза", "Взято", "Средний R", "Остальные", "p", "Порог", "Прошла"], near_rows)}
<h2>Данные</h2><ul>{fresh}</ul>
<p class="muted">Это исследование, не торговая рекомендация. Подтверждённая гипотеза меняет живые сигналы только после
одобрения владельца.</p>
</main></body></html>"""
