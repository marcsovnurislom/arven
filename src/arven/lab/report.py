"""The lab's HTML report (self-contained, Russian): the funnel, what is incubating, the near misses and the totals."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from typing import Any

from arven.lab.ledger import Ledger

STATUS_RU = {"RUNNING": "идёт", "SUPPORTED": "ПОДТВЕРЖДЕНА", "RETIRED": "снята", "ORPHAN": "нет в списке",
             "SECONDARY": "сопутствующая"}
CLASS_RU = {"crypto": "крипта", "metals": "металлы", "fx": "валюты"}
PERIOD_RU = {"development": "разработка", "validation": "валидация", "forward": "живой период"}


def _d(ms: int | None) -> str:
    return "-" if ms is None else datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M")


def _day(ms: int | None) -> str:
    return "-" if ms is None else datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


def _r(x: float | None, digits: int = 3) -> str:
    return "-" if x is None else f"{x:+.{digits}f}"


def _pct(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x:+.{digits}f} %"


def _px(x: float | None) -> str:
    if x is None:
        return "-"
    return f"{x:,.2f}".replace(",", " ") if x >= 100 else (f"{x:.4f}" if x >= 1 else f"{x:.6f}")


PERIOD_COLORS = ("#64748b", "#3b5bdb", "#0f7b3f", "#999")
STAGE_RU = {"registered": "поставлена на живую проверку", "lead": "выбрана ведущей гипотезой идеи",
            "look": "плановая проверка", "verdict": "вердикт живой проверки", "watch": "в листе наблюдения",
            "watch_plan": "план проверки (лист наблюдения)", "watch_look": "плановая проверка (лист наблюдения)",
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


def _status(x: dict[str, Any]) -> str:
    cls = {"SUPPORTED": "good", "RETIRED": "bad"}.get(x.get("status", ""), "")
    return (f"<b class='{cls}'>{STATUS_RU.get(x.get('status', ''), x.get('status', ''))}</b>"
            + (f"<div class='muted'>{html.escape(x['reason'])}</div>" if x.get("reason") else ""))


def _change(x: dict[str, Any]) -> str:
    """One line for the "what changed" table."""
    r = x["result"]
    if x["stage"] == "lead":
        return f"проверки на неделях {', '.join(map(str, r['looks']))} после регистрации"
    if x["stage"] == "watch_plan":
        return (f"проверяема, {r['rate_per_month']:.1f} сделки в месяц" if r.get("testable") and r.get("rate_per_month") is not None
                else ("проверяема" if r.get("testable") else "не проверяема"))
    if x["stage"] in ("look", "watch_look"):
        return f"неделя {r['week']}: p {r['p']:.2g} при пороге {r['alpha']:.2g} - {STATUS_RU.get(r['status'], r['status'])}"
    if r.get("status"):
        return STATUS_RU.get(r["status"], r["status"]) + (f": {r['reason']}" if r.get("reason") else "")
    return "пройдена" if r.get("pass") else ("не пройдена" if "pass" in r else "")


def _checks(x: dict[str, Any]) -> str:
    """The looks already held and the date of the next one (section 14)."""
    plan = x.get("plan") or {}
    if not plan.get("alpha_total"):
        return "<span class='muted'>не судится</span>" if x.get("status") == "SECONDARY" else ""
    out = [f"{lk['week']} нед.: p {lk['p']:.2g} при пороге {lk['alpha']:.2g}, {lk['n']} сделок" for lk in x.get("looks", [])]
    if x.get("next_look_ms"):
        out.append(f"следующая проверка <b>{_day(x['next_look_ms'])}</b>")
    looks = plan.get("looks") or []
    out.append(f"<span class='muted'>недели {', '.join(map(str, looks))}; порог на проверку "
               f"{plan['alpha_total'] / max(1, len(looks)) / plan.get('tail_factor', 1.0):.2g}; блок {plan['block_weeks']} нед.</span>")
    return "<br>".join(out)


def _position_rows(positions: list[dict[str, Any]], carry: bool) -> list[list[str]]:
    rows = []
    for p in positions:
        side = "спот лонг + фьючерс шорт" if carry else ("лонг" if p.get("side", 1) > 0 else "шорт")
        if p["state"] == "open":
            detail = (f"финансирование {_pct(p['funding_pct'])}"
                      + ("" if p.get("hedge_pct") is None else f", хедж {_pct(p['hedge_pct'])}")) if carry else f"{_r(p['net_r'], 2)} R"
            rows.append([html.escape(p["market"]), f"<b>в позиции</b>: {side}", _d(p["entry_ms"]), _px(p["entry"]), _px(p["last"]),
                         f"{_pct(p['net_pct'])} <span class='muted'>({detail})</span>", _d(p["exit_ms"])])
        elif p["state"] == "pending":
            rows.append([html.escape(p["market"]), f"вход на следующем часе: {side}", _d(p["entry_ms"]), "-", _px(p["last"]), "-",
                         _d(p["exit_ms"])])
        else:
            note = "вне позиции"
            if p.get("wait") == "breakout":
                note += f"; лонг, если час закроется выше {_px(p['level_up'])} ({_pct(p['up_pct'], 1)} от цены)"
                if "level_down" in p:
                    note += f"; шорт ниже {_px(p['level_down'])} ({_pct(p['down_pct'], 1)})"
            elif p.get("wait") == "funding":
                note += f"; ждёт ставку выше {p['thr_bps']:.1f} б.п. (средняя за 3 дня {p['mean_rate_bps']:+.2f} б.п.)"
            rows.append([html.escape(p["market"]), note, "-", "-", _px(p["last"]), "-", "-"])
    return rows


def _today(items: list[dict[str, Any]]) -> str:
    """Section 15: the paper positions of the entry hypotheses under forward check and their history in plain terms."""
    out = []
    for x in items:
        if not x.get("positions") and not x.get("practical"):
            continue
        as_of = max((p["as_of_ms"] for p in x.get("positions") or []), default=None)
        carry = str(x.get("family", "")).startswith("funding_carry")
        out.append(f"<h3>{html.escape(x['describe'])}</h3><p class='muted'>Данные на {_d(as_of)} UTC.</p>")
        out.append(_table(["Рынок", "Сейчас", "Вход", "Цена входа", "Последняя цена", "Если закрыть сейчас, после издержек",
                           "Плановый выход"], _position_rows(x.get("positions") or [], carry)))
        prows = [[PERIOD_RU[r["period"]], f"{r['months']:.0f}", str(r["markets"]), str(r["trades"]), _pct(r["month_pct"]),
                  _pct(r["worst_month_pct"]), f"-{r['max_dd_pct']:.1f} %",
                  "-" if "bh_month_pct" not in r else _pct(r["bh_month_pct"]),
                  "-" if "bh_fall_pct" not in r else f"-{r['bh_fall_pct']:.0f} %"] for r in x.get("practical") or []]
        unit = ("% от номинала позиции. Чтобы держать спот и шорт одновременно, капитал нужен больше номинала."
                if carry else "% от капитала: счёт поделён поровну между рынками, одна доля на позицию, без плеча.")
        out.append(f"<p class='muted'>История гипотезы в понятных единицах, {unit} Результат засчитан при закрытии сделки, "
                   f"издержки учтены, прибыль не реинвестируется. «Купить и держать» — те же рынки равными долями на весь "
                   f"период. Это прошлое, не прогноз.</p>")
        out.append(_table(["Период", "Месяцев", "Рынков", "Сделок", "В среднем за месяц", "Худший месяц", "Макс. просадка",
                           "Купить и держать: за месяц", "Купить и держать: падение от пика"], prows))
    return "".join(out) or "<p class='muted'>пусто</p>"


def _s7_classes(cells: list[dict[str, Any]]) -> str:
    rows = []
    for c in cells:
        row = [html.escape(c["scope"]), CLASS_RU.get(c["class"], c["class"])]
        for period in ("development", "validation", "forward"):
            v = c[period]
            cls = "" if v["mean_r"] is None else ("good" if v["mean_r"] > 0 else "bad")
            row += [str(v["n"]), f"<span class='{cls}'>{_r(v['mean_r'])}</span>"]
        row.append(_r(c["forward"]["total_r"], 1))
        rows.append(row)
    return _table(["Версия", "Рынки", "Разработка: сделок", "средний R", "Валидация: сделок", "средний R",
                   "Живой период: сделок", "средний R", "итого R"], rows)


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

    order = {"lead": 0, "secondary": 1}
    inc = sorted(summary["incubating"], key=lambda x: order.get(x.get("role", ""), 2))
    inc_rows = [[html.escape(x["describe"]), "<b>ведущая</b>" if x.get("role") == "lead" else "сопутствующая", _day(x["registered_ms"]),
                 str(x.get("n", 0)), _r(x.get("mean_r")), _r(x.get("total_r"), 1), _checks(x), _status(x), _spark(x.get("curve") or [])]
                for x in inc]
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
    watch_rows = [[html.escape(x["describe"]), _day(x["watched_ms"]),
                   "-" if (x.get("plan") or {}).get("rate_per_month") is None else f"{x['plan']['rate_per_month']:.1f}",
                   str(x.get("n", 0)), _r(x.get("mean_r")), _r(x.get("total_r"), 1), _checks(x), _status(x), _spark(x.get("curve") or [])]
                  for x in sorted(summary.get("watching", []), key=lambda x: x.get("status") != "RUNNING")]
    pre_rows = [[html.escape(x["describe"]), str(x["n"]), _r(x.get("mean_r")), _r(x.get("total_r"), 1),
                 "-" if x.get("p") is None else f"{x['p']:.2g}", _r(x.get("control_p95")),
                 {"pass": "<b class='good'>пройдена</b>", "fail": "<b class='bad'>провал - снята</b>", "few": "мало сделок"}[x["status"]]]
                for x in summary.get("prehistory", [])]
    change_rows = [[STAGE_RU.get(x["stage"], x["stage"]), html.escape(x["describe"]), html.escape(_change(x))]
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
    leads = [x for x in summary["incubating"] if x.get("role") == "lead"]
    nxt = min((x["next_look_ms"] for x in summary["incubating"] + summary.get("watching", []) if x.get("next_look_ms")), default=None)
    verdict = ("Пока ни одна гипотеза не прошла все ступени. Это честный результат: в признаках, известных в момент сетапа, "
               "не найдено устойчивого способа отделить хорошие сделки S7 от плохих." if not summary["incubating"] else
               f"Идей на живой проверке: {len(leads)} (вариантов: {len(summary['incubating'])}). Вердикт выносится только в "
               f"заранее назначенные даты и только по сделкам после регистрации. Ближайшая проверка: {_day(nxt)}.")
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>ARVEN Lab - отчёт</title>
<style>
body{{font:15px/1.5 system-ui,Segoe UI,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}}
main{{max-width:1180px;margin:0 auto;padding:28px 24px 60px}}
h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:19px;margin:34px 0 10px}} h3{{font-size:15px;margin:22px 0 4px}}
.muted{{color:#6b7280}} .cards{{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}}
.card{{background:#fff;border:1px solid #e3e6eb;border-radius:10px;padding:12px 16px;min-width:150px}}
.card b{{display:block;font-size:24px}} .card span{{color:#6b7280;font-size:13px}}
table{{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e3e6eb;border-radius:8px;font-size:13.5px}}
th,td{{padding:7px 10px;border-bottom:1px solid #eef0f3;text-align:left;vertical-align:top}}
th{{background:#f0f2f5;font-weight:600}} .good{{color:#0f7b3f}} .bad{{color:#b42318}}
svg{{display:block}} .box{{background:#fff;border-left:4px solid #3b5bdb;padding:12px 16px;border-radius:6px;margin:16px 0}}
.warn{{border-left-color:#b45309}}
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
<div class="card"><b>{summary['k_total']}</b><span>идей на живой проверке</span></div>
<div class="card"><b>{summary.get('k_watch', 0)}</b><span>в листе наблюдения (проверяемых)</span></div>
<div class="card"><b>{c['new']}</b><span>новых в этом прогоне</span></div>
</div>
<p class="muted">Сделок S7 в базе: разработка {rows['development']}, валидация {rows['validation']}, живой период {rows['forward']}.
Порог значимости на разработке: 0.05 / M = {0.05 / max(1, summary['m_total']):.2g}. Закрытый тест не используется.</p>
<h2>Живая проверка (инкубация)</h2>
<p class="muted">Считаются только сделки, появившиеся после регистрации. У каждой идеи одна <b>ведущая</b> гипотеза: только по ней
выносится вердикт. Остальные варианты той же идеи показаны для сведения. Вердикт выносится не каждую ночь, а в заранее
назначенные даты: через 26, 39, 52, 78 и 104 недели после регистрации. Частые проверки пропускают случайную удачу.
Проверка проводится, только если к ней набирается не меньше 17 независимых блоков данных: чем дольше гипотеза держит
позицию, тем длиннее блок и тем позже первая проверка. Подтверждение: не меньше 60 сделок и p ниже порога проверки.
Числа между проверками — промежуточные, решений по ним нет.</p>
{_table(["Гипотеза", "Роль", "Зарегистрирована", "Сделок", "Средний R", "Итого R", "Проверки", "Статус",
         "Накопленный R: разработка / валидация / живой"], inc_rows)}
<h2>Что кандидаты делают сегодня (бумажные позиции)</h2>
<div class="box warn">Это бумажные позиции гипотез, которые ещё <b>не подтверждены</b>. Не сигналы и не рекомендации: раздел
показывает, как выглядела бы работа по правилу сегодня и что оно давало в прошлом.</div>
{_today([x for x in inc if x.get("role") == "lead"] + list(summary.get("watching", [])))}
<h2>Лист наблюдения</h2>
<p class="muted">Ближайшие к проходу гипотезы и самообучающаяся модель: проверяются только на сделках после постановки в лист,
в те же назначенные даты и так же строго. Гипотеза, которая даёт меньше 2.5 сделки в месяц, снимается сразу: нужные
60 сделок она не наберёт за два года. Живые сигналы лист не меняет.</p>
{_table(["Гипотеза", "В листе с", "Сделок в месяц", "Сделок", "Средний R", "Итого R", "Проверки", "Статус", "Накопленный R"], watch_rows)}
<h2>S7 по классам рынков</h2>
<div class="box warn"><b>S7 на крипте — не кандидат</b> (решение владельца 2026-12-09): в минусе и на разработке, и в живом
периоде. Сделки продолжают записываться: они нужны фабрике для сравнения. S7 v2 на металлах и валютах стоит в листе
наблюдения и судится только по новым сделкам.</div>
{_s7_classes(summary.get("s7_by_class", []))}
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
