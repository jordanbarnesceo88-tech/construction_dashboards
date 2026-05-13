"""Provision Superset: connect Google Sheet, register dataset, build dashboards.

Builds two dashboards:
  1. "Портфель проектов" — portfolio overview with KPIs, cross-filters, native filters
  2. "Карточка проекта" — single-project deep-dive (filter to one project)

Idempotent: re-runs reuse objects by name.
"""
import argparse
import json
import os
import re
import sys
import time
import unicodedata
import uuid
from typing import Any

import requests

BASE = os.getenv("SUPERSET_BASE_URL", "http://localhost:8088").rstrip("/")
USER = os.getenv("ADMIN_USERNAME", "admin")
PASS = os.getenv("ADMIN_PASSWORD", "analyst")

DEFAULT_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1dOkJQzqstwj2ExgYjO7GHXR80tqzCmxIiB_5pdAW1PM/edit#gid=0"
)
DB_NAME = "Google Sheets — Проекты"

# Per-group names — set by apply_group() before main work runs.
SHEET_URL: str = DEFAULT_SHEET_URL
GROUP_LABEL: str = ""
DATASET_NAME: str = "projects_weekly"
DASH_PORTFOLIO: str = "Портфель проектов — еженедельный отчёт"
DASH_PROJECT: str = "Карточка проекта — детальный разрез"


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "_", s.lower())
    return s.strip("_") or "g"


def apply_group(group_label: str, sheet_url: str) -> None:
    global SHEET_URL, GROUP_LABEL, DATASET_NAME, DASH_PORTFOLIO, DASH_PROJECT, CLEAN_SQL
    SHEET_URL = sheet_url
    GROUP_LABEL = (group_label or "").strip()
    if GROUP_LABEL:
        DATASET_NAME = f"projects_weekly_{_slug(GROUP_LABEL)}"
        DASH_PORTFOLIO = f"Портфель проектов — {GROUP_LABEL}"
        DASH_PROJECT = f"Карточка проекта — {GROUP_LABEL}"
    else:
        DATASET_NAME = "projects_weekly"
        DASH_PORTFOLIO = "Портфель проектов — еженедельный отчёт"
        DASH_PROJECT = "Карточка проекта — детальный разрез"
    CLEAN_SQL = _build_clean_sql(SHEET_URL)


# ---------- HTTP helpers ----------

session = requests.Session()


def login() -> None:
    """Use form-based session login (Superset's list APIs filter out results
    when called with JWT-only auth in some 4.x builds)."""
    import re

    # JWT for endpoints that prefer it
    r = session.post(
        f"{BASE}/api/v1/security/login",
        json={"username": USER, "password": PASS, "provider": "db", "refresh": True},
        timeout=30,
    )
    r.raise_for_status()
    session.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    # Session cookie via the HTML login form
    r = session.get(f"{BASE}/login/", timeout=30)
    r.raise_for_status()
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r.text)
    if m:
        form_csrf = m.group(1)
        r = session.post(
            f"{BASE}/login/",
            data={"username": USER, "password": PASS, "csrf_token": form_csrf},
            allow_redirects=False,
            timeout=30,
        )
        # 302 to root = success
    r = session.get(f"{BASE}/api/v1/security/csrf_token/", timeout=30)
    r.raise_for_status()
    session.headers["X-CSRFToken"] = r.json()["result"]
    session.headers["Referer"] = BASE


def api(method: str, path: str, **kwargs) -> dict[str, Any]:
    backoff = 0.5
    for attempt in range(6):
        r = session.request(method, f"{BASE}{path}", timeout=60, **kwargs)
        if r.status_code == 429:
            time.sleep(backoff)
            backoff *= 2
            continue
        if r.status_code >= 400:
            print(f"[ERR] {method} {path} → {r.status_code}\n{r.text[:1500]}", file=sys.stderr)
            r.raise_for_status()
        return r.json() if r.text else {}
    raise RuntimeError(f"giving up after 429s on {method} {path}")


# ---------- Database & dataset ----------

def _build_clean_sql(sheet_url: str) -> str:
    return f"""
SELECT
  "Уникальный ID проекта"                                                 AS project_id_raw,
  "Наименование объекта"                                                   AS project,
  "№ договора, дата"                                                       AS contract,
  "Куратор Заказчика"                                                      AS curator_client,
  "Куратор Подрядчика"                                                     AS curator_contractor,
  "Ответственный на участке"                                               AS site_lead,
  "Не начато / В работе / Приостановлено / Завершено"                     AS status,
  "Стадия проекта (ПД / РД / СМР / ПНР / Ввод)"                           AS stage,
  "RAG: Зелёный / Жёлтый / Красный"                                        AS rag,
  "Плановая дата начала"                                                   AS plan_start,
  "Плановая дата окончания"                                                AS plan_end,
  "Фактическая дата начала"                                                AS fact_start,
  "Факт./прогнозная дата окончания"                                        AS fact_end,
  "Отклонение по срокам (дни), формула"                                    AS schedule_dev_days,
  "Причины задержек"                                                       AS delay_reasons,
  "Прогресс СМР план (%)"                                                  AS progress_plan_pct,
  "Прогресс СМР факт (%)"                                                  AS progress_fact_pct,
  "Отклонение прогресса (%), формула"                                      AS progress_dev_pct,
  "Утверждённый бюджет контракта (тыс.руб. без НДС)"                       AS budget_total,
  "Утверждённый бюджет на дату (тыс.руб. без НДС)"                         AS budget_to_date,
  "Остаток незачтенного аванса (тыс.руб. без НДС)"                         AS advance_remaining,
  "Факт. выручка итого (тыс.руб. без НДС)"                                 AS revenue_fact,
  "Остаток по освоению (тыс.руб. без НДС)"                                 AS remaining_to_complete,
  "Освоение бюджета (%), формула"                                          AS budget_used_pct,
  "Факт. дебиторская залолженность (тыс. руб.)"                            AS ar,
  "Кредиторка просрочка (тыс.руб.) — Бухг."                                AS ap_overdue,
  "Объём работ план за месяц — Прораб"                                     AS work_plan_month,
  "Объём работ факт за месяц (млн. руб)— Прораб"                           AS work_fact_month,
  "Производительность (%), формула"                                        AS productivity_pct,
  "Простои (часы) за неделю — Прораб"                                      AS downtime_hours,
  "Причины простоя — Прораб"                                               AS downtime_reasons,
  "Инциденты ТБ за неделю — ОТиПБ"                                         AS safety_incidents,
  "Информация по ТБ (текст)"                                               AS safety_text,
  "Кол-во активных рисков"                                                 AS active_risks,
  "Финансовый эффект рисков (тыс.руб.)"                                    AS risk_financial_impact,
  "Описание ключевых рисков"                                               AS risk_description,
  "Субподрядчик (название, вид работ)"                                     AS subcontractor,
  "Статус субподряда"                                                      AS subcontractor_status,
  "Кол-во активных подрядчиков"                                            AS active_contractors,
  "Техника на объекте"                                                     AS equipment,
  "Состояние техники"                                                      AS equipment_status,
  "Затраты на ГСМ (бухгалтерия) "                                          AS fuel_costs,
  "Трудовые ресурсы факт"                                                  AS labor_fact,
  "Требуемые трудовые ресурсы"                                             AS labor_required,
  "Юридическая тема"                                                       AS legal_topic,
  "Текущий статус"                                                         AS legal_status,
  "Юридический срок/комментарий"                                           AS legal_comment,
  "Примечание общее"                                                       AS notes
FROM "{sheet_url}"
""".strip()


CLEAN_SQL: str = _build_clean_sql(DEFAULT_SHEET_URL)


def ensure_database() -> int:
    existing = api("GET", "/api/v1/database/?q=(page_size:100)")
    for row in existing.get("result", []):
        if row.get("database_name") == DB_NAME:
            return row["id"]
    body = {
        "database_name": DB_NAME,
        "engine": "gsheets",
        "sqlalchemy_uri": "gsheets://",
        "expose_in_sqllab": True,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "allow_run_async": False,
        "extra": json.dumps({"engine_params": {}, "metadata_params": {}}),
    }
    return api("POST", "/api/v1/database/", json=body)["id"]


def ensure_dataset(db_id: int) -> int:
    existing = api("GET", "/api/v1/dataset/?q=(page_size:100)")
    for row in existing.get("result", []):
        if row.get("table_name") == DATASET_NAME:
            ds_id = row["id"]
            api("PUT", f"/api/v1/dataset/{ds_id}", json={"sql": CLEAN_SQL})
            return ds_id
    body = {
        "database": db_id,
        "table_name": DATASET_NAME,
        "sql": CLEAN_SQL,
        "is_managed_externally": False,
    }
    return api("POST", "/api/v1/dataset/", json=body)["id"]


def refresh_columns(ds_id: int) -> None:
    try:
        api("PUT", f"/api/v1/dataset/{ds_id}/refresh")
    except Exception as e:
        print(f"  (refresh_columns warned: {e})")


# ---------- Charts ----------

def m(sql: str, label: str) -> dict:
    return {
        "expressionType": "SQL",
        "sqlExpression": sql,
        "label": label,
        "optionName": f"metric_{uuid.uuid4().hex[:8]}",
    }


_chart_index: dict[str, int] = {}

def _refresh_chart_index() -> None:
    _chart_index.clear()
    page = 0
    while True:
        r = api("GET", f"/api/v1/chart/?q=(page:{page},page_size:100)")
        for row in r.get("result", []):
            _chart_index[row["slice_name"]] = row["id"]
        if len(r.get("result", [])) < 100:
            break
        page += 1


def _scoped_name(name: str) -> str:
    """Suffix chart names with the group label so each group's charts are
    distinct objects (different groups own different dashboards)."""
    if GROUP_LABEL:
        return f"{name} — {GROUP_LABEL}"
    return name


def create_chart(name: str, ds_id: int, viz_type: str, params: dict) -> int:
    if not _chart_index:
        _refresh_chart_index()
    slice_name = _scoped_name(name)
    body = {
        "slice_name": slice_name,
        "viz_type": viz_type,
        "datasource_id": ds_id,
        "datasource_type": "table",
        "params": json.dumps(params),
    }
    if slice_name in _chart_index:
        cid = _chart_index[slice_name]
        api("PUT", f"/api/v1/chart/{cid}", json=body)
        return cid
    cid = api("POST", "/api/v1/chart/", json=body)["id"]
    _chart_index[slice_name] = cid
    return cid


def chart_big_number(
    name: str, ds_id: int, subheader: str, metric_sql: str,
    number_format: str = "SMART_NUMBER",
) -> int:
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "big_number_total",
        "metric": m(metric_sql, subheader),
        "adhoc_filters": [],
        "header_font_size": 0.2,
        "subheader_font_size": 0.085,
        "y_axis_format": number_format,
        "time_format": "smart_date",
        "subheader": subheader,
    }
    return create_chart(name, ds_id, "big_number_total", params)


def chart_pie(
    name: str, ds_id: int, dimension: str,
    metric_label: str = "Проекты",
    metric_sql: str = "COUNT(*)",
    number_format: str = "SMART_NUMBER",
) -> int:
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "pie",
        "groupby": [dimension],
        "metric": m(metric_sql, metric_label),
        "adhoc_filters": [],
        "row_limit": 50,
        "sort_by_metric": True,
        "color_scheme": "supersetColors",
        "show_legend": True,
        "legendType": "scroll",
        "legendOrientation": "right",
        "label_type": "key_value_percent",
        "number_format": number_format,
        "show_labels": True,
        "labels_outside": True,
        "outerRadius": 70,
        "donut": True,
        "innerRadius": 30,
    }
    return create_chart(name, ds_id, "pie", params)


def chart_bar(
    name: str, ds_id: int, dimension: str,
    metric_sql: str | list[tuple[str, str]],
    metric_label: str = "Значение",
    horizontal: bool = False,
    row_limit: int = 50,
    filters: list[dict] | None = None,
    y_axis_format: str = "SMART_NUMBER",
) -> int:
    if isinstance(metric_sql, list):
        metrics = [m(sql, lbl) for sql, lbl in metric_sql]
    else:
        metrics = [m(metric_sql, metric_label)]
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "dist_bar",
        "metrics": metrics,
        "groupby": [dimension],
        "adhoc_filters": filters or [],
        "row_limit": row_limit,
        "color_scheme": "supersetColors",
        "show_legend": len(metrics) > 1,
        "rich_tooltip": True,
        "y_axis_format": y_axis_format,
        "bar_stacked": False,
        "show_value": True,
        "orientation": "horizontal" if horizontal else "vertical",
    }
    return create_chart(name, ds_id, "dist_bar", params)


def chart_table(
    name: str, ds_id: int,
    columns: list[str],
    filters: list[dict] | None = None,
    row_limit: int = 100,
) -> int:
    params = {
        "datasource": f"{ds_id}__table",
        "viz_type": "table",
        "query_mode": "raw",
        "all_columns": columns,
        "adhoc_filters": filters or [],
        "row_limit": row_limit,
        "table_timestamp_format": "smart_date",
        "page_length": 25,
        "include_search": True,
        "show_cell_bars": True,
        "color_pn": True,
        "align_pn": False,
    }
    return create_chart(name, ds_id, "table", params)


# ---------- Dashboards ----------

def ensure_dashboard(title: str) -> int:
    existing = api("GET", "/api/v1/dashboard/?q=(page_size:100)")
    for row in existing.get("result", []):
        if row.get("dashboard_title") == title:
            return row["id"]
    return api(
        "POST", "/api/v1/dashboard/",
        json={"dashboard_title": title, "published": True},
    )["id"]


def make_filter(name: str, column: str, ds_id: int,
                multi: bool = True,
                default_first: bool = False) -> dict:
    fid = f"NATIVE_FILTER-{uuid.uuid5(uuid.NAMESPACE_DNS, name).hex[:10]}"
    return {
        "id": fid,
        "name": name,
        "filterType": "filter_select",
        "targets": [{"datasetId": ds_id, "column": {"name": column}}],
        "controlValues": {
            "enableEmptyFilter": False,
            "defaultToFirstItem": default_first,
            "inverseSelection": False,
            "multiSelect": multi,
            "searchAllOptions": False,
        },
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
        "cascadeParentIds": [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "type": "NATIVE_FILTER",
        "description": "",
    }


def _row(pos: dict, parents: list[str], row_idx: str,
         items: list[tuple], chart_ids: dict[str, int]) -> str:
    """Add a single ROW with the listed items.

    items: list of either
      ("chart", key, w, h)
      ("markdown", w, h, code)
    Returns the row id added.
    """
    row_id = f"ROW-{row_idx}"
    child_ids: list[str] = []
    for ci, item in enumerate(items):
        kind = item[0]
        if kind == "chart":
            _, key, w, h = item
            cid = f"CHART-{row_idx}-{ci}"
            pos[cid] = {
                "id": cid, "type": "CHART",
                "meta": {
                    "chartId": chart_ids[key], "width": w, "height": h,
                    "sliceName": key, "uuid": str(uuid.uuid4()),
                },
                "children": [],
                "parents": parents + [row_id],
            }
            child_ids.append(cid)
        elif kind == "markdown":
            _, w, h, code = item
            mid = f"MARKDOWN-{row_idx}-{ci}"
            pos[mid] = {
                "id": mid, "type": "MARKDOWN",
                "meta": {"width": w, "height": h, "code": code},
                "children": [],
                "parents": parents + [row_id],
            }
            child_ids.append(mid)
    pos[row_id] = {
        "id": row_id, "type": "ROW",
        "meta": {"background": "BACKGROUND_TRANSPARENT"},
        "children": child_ids,
        "parents": parents,
    }
    return row_id


def build_position_tabbed(
    chart_ids: dict[str, int],
    tabs: list[tuple[str, list[list[tuple]]]],
    dash_title: str,
) -> dict:
    """Position JSON with a TABS layout.

    tabs: [(tab_name, [row, row, ...]), ...]
    Each row is a list of items per `_row()`.
    """
    pos: dict[str, Any] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "meta": {},
                    "children": ["GRID_ID"], "parents": []},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "meta": {},
                    "children": ["TABS-MAIN"], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER",
                      "meta": {"text": dash_title},
                      "children": [], "parents": ["ROOT_ID"]},
        "TABS-MAIN": {
            "id": "TABS-MAIN", "type": "TABS", "meta": {},
            "children": [], "parents": ["ROOT_ID", "GRID_ID"],
        },
    }
    tab_ids: list[str] = []
    for ti, (tab_name, rows) in enumerate(tabs):
        tab_id = f"TAB-{ti}"
        tab_parents = ["ROOT_ID", "GRID_ID", "TABS-MAIN"]
        row_ids: list[str] = []
        for ri, row_items in enumerate(rows):
            row_idx = f"{ti}-{ri}"
            rid = _row(pos, tab_parents + [tab_id], row_idx, row_items, chart_ids)
            row_ids.append(rid)
        pos[tab_id] = {
            "id": tab_id, "type": "TAB",
            "meta": {"text": tab_name, "defaultText": "Tab", "placeholder": "Tab"},
            "children": row_ids,
            "parents": tab_parents,
        }
        tab_ids.append(tab_id)
    pos["TABS-MAIN"]["children"] = tab_ids
    return pos


def build_position(chart_ids: dict[str, int], rows: list[list[tuple[str, int, int]]],
                   dash_title: str) -> dict:
    """Flat layout (no tabs). Accepts the older row format with (key, w, h) tuples."""
    converted = [
        [("chart", key, w, h) for key, w, h in row]
        for row in rows
    ]
    return build_position_tabbed(chart_ids, [("Дашборд", converted)], dash_title)


def update_dashboard(
    dash_id: int,
    chart_ids: dict[str, int],
    layout,
    title: str,
    filters: list[dict],
    cross_filters: bool = True,
    tabbed: bool = False,
    color_scheme: str = "modernSunset",
) -> None:
    for cid in chart_ids.values():
        try:
            cur = api("GET", f"/api/v1/chart/{cid}")["result"]
            existing_dash = [d["id"] for d in cur.get("dashboards", [])]
            if dash_id not in existing_dash:
                api("PUT", f"/api/v1/chart/{cid}",
                    json={"dashboards": existing_dash + [dash_id]})
        except Exception as e:
            print(f"  (chart {cid} dashboard attach warn: {e})")

    if tabbed:
        pos = build_position_tabbed(chart_ids, layout, title)
    else:
        pos = build_position(chart_ids, layout, title)
    json_metadata = {
        "color_scheme": color_scheme,
        "label_colors": {
            "В работе": "#1f9d55",
            "Приостановлено": "#f6993f",
            "Не начато": "#8795a1",
            "Завершено": "#3490dc",
            "Красный": "#e3342f",
            "Жёлтый": "#ffed4a",
            "Зелёный": "#38c172",
        },
        "shared_label_colors": {},
        "cross_filters_enabled": cross_filters,
        "native_filter_configuration": filters,
        "global_chart_configuration": {
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "chartsInScope": list(chart_ids.values()),
        },
        "default_filters": "{}",
        "refresh_frequency": 0,
    }
    api("PUT", f"/api/v1/dashboard/{dash_id}", json={
        "position_json": json.dumps(pos),
        "json_metadata": json.dumps(json_metadata),
        "published": True,
    })


# ---------- Build: portfolio dashboard ----------

def build_portfolio(ds_id: int) -> None:
    print("building charts for portfolio dashboard…")
    c: dict[str, int] = {}

    # ===== KPI ROW 1: portfolio status =====
    c["kpi_projects_total"]  = chart_big_number("Всего проектов", ds_id, "Всего", "COUNT(*)")
    c["kpi_projects_active"] = chart_big_number("В работе", ds_id, "В работе",
        "SUM(CASE WHEN status = 'В работе' THEN 1 ELSE 0 END)")
    c["kpi_projects_paused"] = chart_big_number("Приостановлено", ds_id, "Приостановлено",
        "SUM(CASE WHEN status = 'Приостановлено' THEN 1 ELSE 0 END)")
    c["kpi_budget_total"]    = chart_big_number("Совокупный бюджет (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(budget_total)")

    # ===== KPI ROW 2: financials =====
    c["kpi_revenue_total"]   = chart_big_number("Σ Выручка (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(revenue_fact)")
    c["kpi_ar_total"]        = chart_big_number("Σ Дебиторка (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(ar)")
    c["kpi_ap_overdue"]      = chart_big_number("Σ Кредиторка просрочка (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(ap_overdue)")
    c["kpi_remaining"]       = chart_big_number("Σ Остаток освоения (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(remaining_to_complete)")

    # ===== KPI ROW 3: risk & safety =====
    c["kpi_risks_active"]    = chart_big_number("Σ Активных рисков", ds_id, "рисков",
        "SUM(active_risks)")
    c["kpi_risks_impact"]    = chart_big_number("Σ Финэффект рисков (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(risk_financial_impact)")
    c["kpi_safety"]          = chart_big_number("Σ Инциденты ТБ", ds_id, "инцидентов",
        "SUM(safety_incidents)")
    c["kpi_downtime"]        = chart_big_number("Σ Простои (часы)", ds_id, "часов",
        "SUM(downtime_hours)")

    # ===== Visual section: portfolio =====
    c["pie_status"]      = chart_pie("Статусы проектов", ds_id, "status")
    c["pie_budget_status"] = chart_pie(
        "Бюджет по статусам (тыс. ₽)", ds_id, "status",
        metric_label="Бюджет", metric_sql="SUM(budget_total)",
    )

    # ===== Visual section: financials =====
    c["bar_budget"] = chart_bar(
        "Бюджет проектов (тыс. ₽)", ds_id, "project",
        "SUM(budget_total)", "тыс. ₽",
        horizontal=True, row_limit=30,
    )
    c["bar_revenue_vs_budget"] = chart_bar(
        "Бюджет vs Выручка (тыс. ₽)", ds_id, "project",
        [("SUM(budget_total)", "Бюджет"),
         ("SUM(revenue_fact)", "Выручка")],
        horizontal=True, row_limit=30,
    )
    c["bar_budget_used"] = chart_bar(
        "Освоение бюджета", ds_id, "project",
        "AVG(budget_used_pct)", "% освоения",
        horizontal=True, row_limit=30, y_axis_format=".1%",
    )
    c["bar_progress"] = chart_bar(
        "Прогресс СМР факт", ds_id, "project",
        "AVG(progress_fact_pct)", "% факт",
        horizontal=True, row_limit=30, y_axis_format=".1%",
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "progress_fact_pct IS NOT NULL"}],
    )

    # ===== Visual section: schedule & risk =====
    c["bar_dev"] = chart_bar(
        "Отклонение по срокам (дни)", ds_id, "project",
        "AVG(schedule_dev_days)", "Дни",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "schedule_dev_days IS NOT NULL"}],
    )
    c["bar_risks"] = chart_bar(
        "Активные риски по проектам", ds_id, "project",
        "SUM(active_risks)", "Рисков",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "active_risks IS NOT NULL AND active_risks > 0"}],
    )

    # ===== Visual section: operational =====
    c["bar_productivity"] = chart_bar(
        "Производительность (%)", ds_id, "project",
        "AVG(productivity_pct)", "% производ.",
        horizontal=True, row_limit=30, y_axis_format=".1%",
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "productivity_pct IS NOT NULL"}],
    )
    c["bar_downtime"] = chart_bar(
        "Простои (часы)", ds_id, "project",
        "SUM(downtime_hours)", "часов",
        horizontal=True, row_limit=30,
        filters=[{"expressionType": "SQL", "clause": "WHERE",
                  "sqlExpression": "downtime_hours IS NOT NULL AND downtime_hours > 0"}],
    )

    # ===== Registry =====
    c["table_registry"] = chart_table(
        "Реестр проектов", ds_id,
        columns=[
            "project", "status", "stage", "rag",
            "plan_end", "fact_end", "schedule_dev_days",
            "progress_plan_pct", "progress_fact_pct",
            "budget_total", "budget_used_pct",
            "active_risks", "safety_incidents",
        ],
    )

    # ===== Tabbed layout =====
    KPI_H = 18  # slim KPI cards
    CHART_H = 50
    TABLE_H = 70
    MD_H = 6

    md_intro = (
        "### 📊 Портфель проектов\n"
        "Источник: Google Sheets (живая ссылка) · "
        "Используйте фильтры слева и клик по графикам для cross-filter."
    )

    tabs = [
        ("Обзор", [
            [("markdown", 24, MD_H, md_intro)],
            [("chart", "kpi_projects_total", 6, KPI_H),
             ("chart", "kpi_projects_active", 6, KPI_H),
             ("chart", "kpi_projects_paused", 6, KPI_H),
             ("chart", "kpi_budget_total",    6, KPI_H)],
            [("chart", "pie_status", 12, CHART_H),
             ("chart", "pie_budget_status", 12, CHART_H)],
        ]),
        ("Финансы", [
            [("markdown", 24, MD_H, "### 💰 Финансы")],
            [("chart", "kpi_revenue_total", 6, KPI_H),
             ("chart", "kpi_ar_total", 6, KPI_H),
             ("chart", "kpi_ap_overdue", 6, KPI_H),
             ("chart", "kpi_remaining", 6, KPI_H)],
            [("chart", "bar_budget", 12, CHART_H),
             ("chart", "bar_revenue_vs_budget", 12, CHART_H)],
            [("chart", "bar_budget_used", 24, CHART_H)],
        ]),
        ("Производство и сроки", [
            [("markdown", 24, MD_H, "### 🏗️ Производство и сроки")],
            [("chart", "kpi_downtime", 8, KPI_H),
             ("chart", "kpi_safety", 8, KPI_H),
             ("chart", "kpi_risks_active", 8, KPI_H)],
            [("chart", "bar_progress", 12, CHART_H),
             ("chart", "bar_productivity", 12, CHART_H)],
            [("chart", "bar_dev", 12, CHART_H),
             ("chart", "bar_downtime", 12, CHART_H)],
        ]),
        ("Риски", [
            [("markdown", 24, MD_H, "### ⚠️ Риски и безопасность")],
            [("chart", "kpi_risks_active", 8, KPI_H),
             ("chart", "kpi_risks_impact", 8, KPI_H),
             ("chart", "kpi_safety", 8, KPI_H)],
            [("chart", "bar_risks", 24, CHART_H)],
        ]),
        ("Реестр", [
            [("markdown", 24, MD_H,
              "### 📋 Полный реестр проектов\n"
              "Кликните по строке для cross-filter других вкладок.")],
            [("chart", "table_registry", 24, TABLE_H)],
        ]),
    ]

    # ===== Filters =====
    filters = [
        make_filter("Проект", "project", ds_id, multi=True),
        make_filter("Статус", "status", ds_id, multi=True),
        make_filter("Стадия", "stage", ds_id, multi=True),
        make_filter("RAG", "rag", ds_id, multi=True),
        make_filter("Куратор Заказчика", "curator_client", ds_id, multi=True),
    ]

    print("creating/updating portfolio dashboard…")
    dash_id = ensure_dashboard(DASH_PORTFOLIO)
    update_dashboard(dash_id, c, tabs, DASH_PORTFOLIO, filters,
                     cross_filters=True, tabbed=True)
    print(f"  portfolio dash_id={dash_id}  →  {BASE}/superset/dashboard/{dash_id}/")


# ---------- Build: project deep-dive ----------

def build_project(ds_id: int) -> None:
    print("building charts for project deep-dive…")
    c: dict[str, int] = {}

    # KPIs row 1: status & schedule
    c["dd_kpi_budget"]    = chart_big_number("DD: Бюджет (тыс. ₽)", ds_id, "тыс. ₽", "SUM(budget_total)")
    c["dd_kpi_revenue"]   = chart_big_number("DD: Выручка (тыс. ₽)", ds_id, "тыс. ₽", "SUM(revenue_fact)")
    c["dd_kpi_remaining"] = chart_big_number("DD: Остаток освоения (тыс. ₽)", ds_id, "тыс. ₽",
        "SUM(remaining_to_complete)")
    c["dd_kpi_used"]      = chart_big_number("DD: Освоение бюджета", ds_id, "освоено",
        "AVG(budget_used_pct)", number_format=".1%")

    # KPIs row 2: progress & quality
    c["dd_kpi_progress"]     = chart_big_number("DD: Прогресс факт", ds_id, "% факт",
        "AVG(progress_fact_pct)", number_format=".1%")
    c["dd_kpi_productivity"] = chart_big_number("DD: Производительность", ds_id, "произв.",
        "AVG(productivity_pct)", number_format=".1%")
    c["dd_kpi_dev_days"]     = chart_big_number("DD: Отклонение (дни)", ds_id, "дни",
        "AVG(schedule_dev_days)")
    c["dd_kpi_downtime"]     = chart_big_number("DD: Простои (ч)", ds_id, "часов",
        "SUM(downtime_hours)")

    # KPIs row 3: financials & risk
    c["dd_kpi_ar"]      = chart_big_number("DD: Дебиторка (тыс. ₽)", ds_id, "тыс. ₽", "SUM(ar)")
    c["dd_kpi_ap"]      = chart_big_number("DD: Кредиторка просрочка (тыс. ₽)", ds_id, "тыс. ₽", "SUM(ap_overdue)")
    c["dd_kpi_risks"]   = chart_big_number("DD: Активные риски", ds_id, "рисков", "SUM(active_risks)")
    c["dd_kpi_safety"]  = chart_big_number("DD: Инциденты ТБ", ds_id, "инцид.", "SUM(safety_incidents)")

    # Tables
    c["dd_table_schedule"] = chart_table(
        "DD: График и ответственные", ds_id,
        columns=[
            "project", "contract", "status", "stage", "rag",
            "plan_start", "plan_end", "fact_start", "fact_end",
            "schedule_dev_days",
            "curator_client", "curator_contractor", "site_lead",
        ],
    )
    c["dd_table_delays"] = chart_table(
        "DD: Причины задержек и риски", ds_id,
        columns=["project", "delay_reasons", "risk_description",
                 "risk_financial_impact", "active_risks"],
    )
    c["dd_table_resources"] = chart_table(
        "DD: Ресурсы и подряд", ds_id,
        columns=[
            "project", "subcontractor", "subcontractor_status",
            "active_contractors", "equipment", "equipment_status",
            "labor_fact", "labor_required", "fuel_costs",
        ],
    )
    c["dd_table_safety"] = chart_table(
        "DD: ТБ и простои", ds_id,
        columns=["project", "safety_incidents", "safety_text",
                 "downtime_hours", "downtime_reasons"],
    )
    c["dd_table_legal"] = chart_table(
        "DD: Юридический статус и комментарии", ds_id,
        columns=["project", "legal_topic", "legal_status",
                 "legal_comment", "notes"],
    )

    KPI_H = 18
    TABLE_H = 45
    MD_H = 6

    tabs = [
        ("Обзор проекта", [
            [("markdown", 24, MD_H,
              "### 📁 Карточка проекта\n"
              "Выберите проект в фильтре слева для смены контекста.")],
            [("chart", "dd_kpi_budget", 6, KPI_H),
             ("chart", "dd_kpi_revenue", 6, KPI_H),
             ("chart", "dd_kpi_remaining", 6, KPI_H),
             ("chart", "dd_kpi_used", 6, KPI_H)],
            [("chart", "dd_kpi_progress", 6, KPI_H),
             ("chart", "dd_kpi_productivity", 6, KPI_H),
             ("chart", "dd_kpi_dev_days", 6, KPI_H),
             ("chart", "dd_kpi_downtime", 6, KPI_H)],
            [("chart", "dd_kpi_ar", 6, KPI_H),
             ("chart", "dd_kpi_ap", 6, KPI_H),
             ("chart", "dd_kpi_risks", 6, KPI_H),
             ("chart", "dd_kpi_safety", 6, KPI_H)],
            [("chart", "dd_table_schedule", 24, TABLE_H)],
        ]),
        ("Задержки и риски", [
            [("markdown", 24, MD_H, "### ⚠️ Причины задержек и реестр рисков")],
            [("chart", "dd_table_delays", 24, TABLE_H + 10)],
        ]),
        ("Ресурсы и подряд", [
            [("markdown", 24, MD_H, "### 👷 Субподряд, техника, трудовые ресурсы")],
            [("chart", "dd_table_resources", 24, TABLE_H + 10)],
        ]),
        ("ТБ и простои", [
            [("markdown", 24, MD_H, "### 🦺 Безопасность и простои")],
            [("chart", "dd_table_safety", 24, TABLE_H + 10)],
        ]),
        ("Юридика и комментарии", [
            [("markdown", 24, MD_H, "### ⚖️ Юридический статус и общие примечания")],
            [("chart", "dd_table_legal", 24, TABLE_H + 10)],
        ]),
    ]

    filters = [
        make_filter("Проект", "project", ds_id, multi=False, default_first=True),
    ]

    print("creating/updating project deep-dive dashboard…")
    dash_id = ensure_dashboard(DASH_PROJECT)
    update_dashboard(dash_id, c, tabs, DASH_PROJECT, filters,
                     cross_filters=False, tabbed=True)
    print(f"  project dash_id={dash_id}  →  {BASE}/superset/dashboard/{dash_id}/")


# ---------- Main ----------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Provision Superset dashboards from a Google Sheet template.",
    )
    ap.add_argument(
        "--group", default=os.getenv("GROUP", ""),
        help='Human-facing group label; appended to dataset & dashboard names '
             '(e.g. "Хайленд Голд"). Empty = default group.',
    )
    ap.add_argument(
        "--sheet-url", default=os.getenv("SHEET_URL", DEFAULT_SHEET_URL),
        help="Public Google Sheet URL (must be 'anyone with link can view').",
    )
    args = ap.parse_args()

    apply_group(args.group, args.sheet_url)
    print(f"group  = {GROUP_LABEL or '(default)'}")
    print(f"sheet  = {SHEET_URL}")
    print(f"dataset= {DATASET_NAME}")
    print(f"dash 1 = {DASH_PORTFOLIO}")
    print(f"dash 2 = {DASH_PROJECT}")

    print("logging in…")
    login()

    print("ensuring database…")
    db_id = ensure_database()
    print(f"  db_id={db_id}")

    print("ensuring dataset (refreshing SQL)…")
    # Reset the cached chart index between groups so we don't reuse charts
    # owned by another group's dashboards.
    _chart_index.clear()
    ds_id = ensure_dataset(db_id)
    print(f"  ds_id={ds_id}")
    time.sleep(1)
    refresh_columns(ds_id)

    build_portfolio(ds_id)
    build_project(ds_id)

    print("\n✅ done.")


if __name__ == "__main__":
    main()
