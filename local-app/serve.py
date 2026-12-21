"""Run the disclosure lab locally or behind an HTTPS host."""

import argparse
import getpass
import json
import os
import re
import sys
from base64 import b64encode
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, ip_network
from pathlib import Path
from time import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "research"))
sys.path.insert(0, str(ROOT.parent / "prototype"))
from edgar import EdgarClient, EdgarResponseError
from first_ai_call import (
    aggregate_gross_margin,
    annual_gross_margins,
    annual_segment_profit_question,
    answer_text,
    answer_was_truncated,
    apple_may_repurchase_answer,
    apple_net_income_ranking_answer,
    azure_annual_growth_answer,
    azure_annual_growth_question,
    cash_balance_series,
    category_sales_overview,
    filed_passages,
    filing_evidence,
    filing_label,
    report_citations,
    request_answer,
    request_keywords,
    retrieve_from_report,
    revenue_overview,
    segment_profit_answer,
)

APPLE_CATEGORY_FILING = "0000320193-25-000079"
APPLE_WATCH_REVENUE = re.compile(
    r"(?:请问\s*)?(?:Apple\s*Watch|苹果手表)\s*"
    r"(?:在\s*)?(?:(?P<year>20\d{2})\s*财年\s*)?(?:的\s*)?"
    r"(?:净销售额|营收|收入)\s*(?:是|为|有)?\s*多少[？?。]?",
    re.I,
)


def report_period_answer(question, *, report=None):
    """Answer out-of-period sales questions for the Apple 2025 Form 10-K."""
    if report is not None and report["id"] != APPLE_CATEGORY_FILING:
        return None
    match = re.fullmatch(
        r"(?:只根据当前这份 Apple 2025 财年年报[，,]\s*)?"
        r"(?:苹果|Apple)\s*(20\d{2})\s*财年的?全年(?:净)?销售收入(?:是|为)?多少[？?]?",
        question,
        re.I,
    )
    if not match or int(match[1]) <= 2025:
        return None
    source = "https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm"
    return {
        "answer": (
            f"这份 Apple 2025 财年 10-K 的报告期截至 2025 年 9 月 27 日，"
            f"无法据此确定苹果 {match[1]} 财年的全年销售收入。"
            "第 21 页的管理层讨论与分析（Item 7）主要讨论 2025 和 2024 财年及两年的同比变化。"
            "这是该章节的比较范围。"
        ),
        "citations": [
            {
                "passage_id": "cover",
                "label": "Apple 2025 Form 10-K · 封面（报告期）",
                "url": source + "#:~:text=For%20the%20Fiscal%20Year%20Ended%20September%2027%2C%202025",
            },
            {
                "passage_id": "p00231",
                "printed_page": 21,
                "label": "Apple 2025 Form 10-K · 第 21 页 · Item 7（比较范围）",
                "url": source + "#:~:text=This%20Item%20generally%20discusses%202025%20and%202024%20items",
            },
        ],
    }


def format_web_answer(answer, citations):
    answer = re.sub(r"\*\*([^*]+)\*\*", r"\1", answer).strip()
    if not citations:
        return answer
    # Remove the final source line once the page can show verified links below it.
    body = re.sub(
        r"\n[ \t]*(?:来源|出处)[ \t]*[：:][^\n]*(?:\n[ \t]*https://[^\s]+)?\s*\Z",
        "",
        answer,
    ).strip()
    return body or answer


def profitability_clarification(question):
    if (
        re.search(r"业务|分部|产品类别|产品线", question)
        and re.search(r"最不赚钱|最赚钱|最不挣钱|最挣钱", question)
        and not re.search(
            r"净销售额|营收|收入|利润|毛利|净利|营业收益|\b(?:sales|revenue|profit|income|margin)\b",
            question,
            re.I,
        )
    ):
        return {
            "answer": "你想按哪种口径比较？请选择净销售额（卖了多少钱）、利润金额（赚了多少钱），或毛利率（毛利占销售额的比例）。",
            "citations": [],
        }
    return None


def business_growth_year(question, *, default_year="2025"):
    """Identify requests to rank Apple's business categories by annual sales growth."""
    if not re.search(r"业务|产品类别|business|categor(?:y|ies)", question, re.I):
        return None
    if not re.search(r"增长最快|增长最[快高]|(?:增速|增长率)最高|最快增长|fastest.growing|highest growth", question, re.I):
        return None
    if re.search(r"利润|毛利|销量|用户|地区|大中华|美洲|欧洲|季度|环比|累计|绝对|增长额|增量|profit|unit sales|quarter|region|cagr", question, re.I):
        return None
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", question))
    return years.pop() if len(years) == 1 else (default_year if not years else None)


def business_growth_answer(overview, year):
    years = overview["years"]
    if year not in years[1:]:
        return {"answer": f"这张表可比较 2024 和 2025 财年的同比净销售额增速，无法用它比较 {year} 财年。", "citations": [overview["citation"]]}
    index = years.index(year) - 1
    prior = complete_category_sales(overview, years[index])
    current = complete_category_sales(overview, year)
    growth = {name: (amount - prior[name]) / prior[name] for name, amount in current.items()}
    top = max(growth.values())
    names = "、".join(
        "服务（Services）" if name == "Services" else name
        for name, rate in growth.items() if rate == top
    )
    return {
        "answer": f"按 {year} 财年相对 {years[index]} 财年的净销售额同比增长率，苹果增长最快的业务类别是{names}，同比为 {top:+.1%}。",
        "citations": [overview["citation"]],
    }


def three_year_margin_question(question):
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", question))
    return (
        years in ({"2023", "2025"}, {"2023", "2024", "2025"})
        and re.search(r"毛利率|gross margin", question, re.I)
        and re.search(r"三年合计|三年累计|three.year aggregate", question, re.I)
        and re.search(r"Products\s*(?:和|与|、|and|&)\s*Services|产品\s*(?:和|与|、)\s*服务", question, re.I)
        and not re.search(r"平均|逐年|分别每年|预测", question)
    )


def three_year_margin_answer(margins, citations):
    return {
        "answer": f"2023 至 2025 财年合计毛利率为产品（Products）{margins['Products']:.1%}、服务（Services）{margins['Services']:.1%}。分别用三年毛利合计除以三年净销售额合计。",
        "citations": citations,
    }


def business_sales_ranking(question, *, default_year=None):
    """Read the year, rank, and sort order from a category net sales question."""
    if not re.search(r"业务|产品类别", question) or not re.search(r"净销售额|营收", question):
        return None
    if re.search(r"同比|增速|增长|利润|毛利|地区|区域|销量|季度|累计|变化|占比|预测", question):
        return None
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", question))
    ranks = re.findall(r"第\s*([一二三四五六七八九\d]+)\s*([低高])|最([低高少多])", question)
    if len(years) > 1 or len(ranks) != 1 or not (years or default_year):
        return None
    year = years.pop() if years else default_year
    ordinal, direction, extreme = ranks[0]
    positions = {digit: index for index, digit in enumerate("一二三四五六七八九", 1)}
    rank = int(ordinal) if re.fullmatch(r"[0-9]+", ordinal) else positions.get(ordinal, 0) if ordinal else 1
    return year, rank, (direction or extreme) in {"高", "多"}


def complete_category_sales(overview, year):
    """Return the Apple filing's categories after verifying the fiscal-year total."""
    column = overview["years"].index(year)
    rows = overview["categories"]
    values = {row["name"]: row["amounts"][column] for row in rows}
    expected_rows = {"iPhone", "Mac", "iPad", "Wearables, Home and Accessories", "Services", "Total net sales"}
    if len(values) != len(rows) or values.keys() != expected_rows:
        raise ValueError("分类净销售额表的类别不完整或重复。")
    total = values.pop("Total net sales")
    if any(value < 0 for value in values.values()) or sum(values.values()) != total:
        raise ValueError("分类净销售额与总额不一致。")
    return values


def business_sales_answer(overview, ranking):
    """Rank categories only when the requested column reconciles to the reported total."""
    year, rank, descending = ranking
    if year not in overview["years"]:
        years = "、".join(overview["years"])
        return {
            "answer": f"第 {overview['citation']['printed_page']} 页的分类净销售额表只列出 {years} 财年，无法据此确定 {year} 财年的排名或金额。",
            "citations": [overview["citation"]],
        }
    values = complete_category_sales(overview, year)
    amounts = sorted(set(values.values()), reverse=descending)
    if not 1 <= rank <= len(amounts):
        return {"answer": "分类收入表没有所问的名次。", "citations": [overview["citation"]]}
    amount = amounts[rank - 1]
    names = "、".join(name for name, value in values.items() if value == amount)
    return {
        "answer": f"按 {year} 财年净销售额，在年报列出的产品和服务类别中，从{'高到低' if descending else '低到高'}排第 {rank} 的是 {names}，金额为 {amount:,} 百万美元。",
        "citations": [overview["citation"]],
    }


def apple_watch_revenue_answer(overview, year):
    citation = overview["citation"]
    if year not in overview["years"]:
        return {
            "answer": f"这张分类净销售额表未列出 {year} 财年的数据，无法据此确定 Apple Watch 的收入。",
            "citations": [citation],
        }
    sales = complete_category_sales(overview, year)
    parent_amount = sales["Wearables, Home and Accessories"]
    return {
        "answer": (
            f"这张分类净销售额表未单列 Apple Watch 的收入，无法据此确定其 {year} 财年收入。"
            f"表中披露的是「可穿戴设备、家居及配件」整个类别的净销售额，为 {parent_amount:,} 百万美元。"
        ),
        "citations": [citation],
    }


def cash_balance_answer(report_path, question):
    if not re.search(r"现金(?:及|和|与)\s*(?:现金)?等价物|cash and cash equivalents", question, re.I):
        return None
    if re.search(r"受限|限制性|现金流|有价证券|季度|季末|预测|为什么|原因|restricted|cash flow|quarter", question, re.I):
        return None
    if not re.search(r"多少|余额|同比|财年末|相比|增加|减少|多了|少了|balance|year.end", question, re.I):
        return None
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", question))
    if len(years) > 1 and years != {"2024", "2025"}:
        return None
    year = max(years, default="2025")
    amounts, citation = cash_balance_series(report_path)
    if year not in amounts:
        return {"answer": f"第 31 页列出 2025 和 2024 财年末的余额，无法据此确定 {year} 财年末的余额。", "citations": [citation]}
    answer = f"苹果 {year} 财年末的现金及现金等价物为 {amounts[year]:,} 百万美元。"
    if len(years) == 2 or re.search(r"同比|变化|对比|相比|前一年|上年|去年|多了|少了|增加|减少|compare|prior year", question, re.I):
        previous_year = str(int(year) - 1)
        if previous_year in amounts:
            previous = amounts[previous_year]
            change = amounts[year] - previous
            answer += f"{previous_year} 财年末为 {previous:,} 百万美元，金额变化为 {change:+,} 百万美元（同比 {change / previous:+.1%}）。"
        else:
            answer += f"这张表未列出 {previous_year} 财年末的余额，因此无法用它计算这一年的同比。"
    return {"answer": answer, "citations": [citation]}


def annual_margin_answer(report_path, question):
    if not re.search(r"毛利率|gross margin", question, re.I):
        return None
    if not re.search(r"近三年|最近三年|过去三年|三年.*(?:趋势|变化)|last three years|2023\s*(?:至|到|[-–—])\s*2025", question, re.I):
        return None
    if re.search(r"合计|累计|平均|原因|为什么|同比增长率|预测|目标|季度|公司整体|全公司|地区|iPhone|iPad|\bMac\b|Apple Watch|单项|aggregate|average", question, re.I):
        return None
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", question))
    if years and years not in ({"2023", "2025"}, {"2023", "2024", "2025"}):
        return None
    margins, citation = annual_gross_margins(report_path)
    products, services = margins["Products"], margins["Services"]
    series = "，".join(
        f"{year} 财年 {value:.1f}%" for year, value in zip(range(2023, 2026), services)
    )
    products_series = "、".join(f"{value:.1f}%" for value in products)
    return {
        "answer": (
            f"按年报披露的产品（Products）和服务（Services）两大类比较，服务的毛利率三年均较高。"
            f"服务毛利率为 {series}，三年间上升 {services[-1] - services[0]:.1f} 个百分点。"
            f"同期产品毛利率依次为 {products_series}。"
        ),
        "citations": [citation],
    }


def revenue_mix_answer(report_path, question):
    if not (re.search(r"产品|\bproducts\b", question, re.I) and re.search(r"服务|\bservices\b", question, re.I)):
        return None
    compare = re.search(r"拉动|增量贡献|(?:增长|增量)的?贡献|contribution to (?:revenue )?growth", question, re.I)
    share_requested = re.search(r"占比|占总收入|占总营收|占总净销售额|share of|percentage of", question, re.I)
    if not (share_requested or compare) or re.search(r"利润|毛利|销量|地区|季度|预测|原因|为什么|margin|quarter", question, re.I):
        return None
    years = set(re.findall(r"(?<!\d)20\d{2}(?!\d)", question))
    if len(years) > 1:
        return None
    year = next(iter(years), "2025")
    overview = revenue_overview(report_path)
    if year not in overview["years"]:
        return None
    column = overview["years"].index(year)
    sales = {row["name"]: row["amounts"] for row in overview["categories"]}
    total = sales["Total net sales"][column]
    services = sales["Services"][column]
    products = total - services
    answer = (
        f"{year} 财年，产品（Products）净销售额为 {products:,} 百万美元，占 {products / total:.1%}。"
        f"服务（Services）为 {services:,} 百万美元，占 {services / total:.1%}。"
        f"当年合计 {total:,} 百万美元，产品占比更大。"
    )
    if compare and column:
        previous_year = overview["years"][column - 1]
        total_change = total - sales["Total net sales"][column - 1]
        service_change = services - sales["Services"][column - 1]
        product_change = total_change - service_change
        answer += (
            f"按相较 {previous_year} 财年的净销售额增量衡量拉动，"
            f"产品变动 {product_change:+,} 百万美元，服务变动 {service_change:+,} 百万美元。"
        )
        if total_change and product_change != service_change:
            leader, change = max(
                [("产品", product_change), ("服务", service_change)],
                key=lambda item: item[1],
            )
            answer += f"{leader}对增长的拉动更大，贡献了总增量的 {change / total_change:.1%}。"
    elif compare:
        answer += "这张表缺少上一财年的数据，无法比较两类对同比增长的贡献。"
    return {"answer": answer, "citations": [overview["citation"]]}


def handler_for(report_path, key, port, edgar=None, *, public_origin=None, basic_auth=None):
    origin = public_origin or f"http://127.0.0.1:{port}"
    credentials_header = None
    if basic_auth is not None:
        username, password = basic_auth
        credentials_header = b64encode(f"{username}:{password}".encode("utf-8"))

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, body, content_type, *, challenge=False):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if challenge:
                self.send_header("WWW-Authenticate", 'Basic realm="Annual report access", charset="UTF-8"')
            self.end_headers()
            self.wfile.write(body)

        def respond_json(self, status, data):
            self.respond(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def preview_authorized(self):
            if credentials_header is None:
                return True
            scheme, _, credentials = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() == "basic" and compare_digest(credentials.encode("utf-8"), credentials_header):
                return True
            self.respond(401, b"Sign-in required.", "text/plain; charset=utf-8", challenge=True)
            return False

        def do_GET(self):
            target = urlsplit(self.path)
            if target.path == "/health":
                self.respond_json(200, {"status": "ok"})
                return
            if not self.preview_authorized():
                return
            if target.path in {"/companies", "/filings"}:
                self.edgar_lookup(target)
                return
            if target.path == "/revenue":
                if report_path is None:
                    self.respond_json(404, {"error": "本服务未配置 Apple 演示报告。"})
                    return
                try:
                    overview = revenue_overview(report_path)
                except (OSError, ValueError, IndexError, ZeroDivisionError):
                    self.respond_json(500, {"error": "无法读取分类收入表。"})
                    return
                self.respond_json(200, overview)
                return
            if target.path != "/":
                self.send_error(404)
                return
            page = (ROOT / "dist" / "index.html").read_bytes()
            if report_path is None:
                page = page.replace(b'id="sample-button"', b'id="sample-button" hidden', 1)
            self.respond(200, page, "text/html; charset=utf-8")

        def edgar_lookup(self, target):
            if edgar is None:
                self.respond_json(503, {"error": "请配置 SEC_USER_AGENT 后重启服务，以启用 SEC 公司和年报查询。"})
                return
            params = parse_qs(target.query)
            try:
                if target.path == "/companies":
                    query = params.get("q", [""])[0].strip()
                    if not 1 <= len(query) <= 100:
                        self.respond_json(400, {"error": "请输入公司英文名、股票代码或 CIK。"})
                        return
                    self.respond_json(200, {"companies": edgar.search_companies(query)})
                else:
                    cik = params.get("cik", [""])[0]
                    year = params.get("year", [""])[0]
                    if not re.fullmatch(r"\d{10}", cik) or (year and not re.fullmatch(r"(?:19|20)\d{2}", year)):
                        self.respond_json(400, {"error": "公司编号或报告期年份无效。"})
                        return
                    reports = edgar.annual_reports(cik, year, int(time() // 900))
                    self.respond_json(200, {"reports": reports[:20]})
            except HTTPError as error:
                if error.code == 404 and target.path == "/companies" and query.isdecimal():
                    self.respond_json(200, {"companies": []})
                    return
                detail = "，可尝试用 SEC 公司编号（CIK）搜索" if target.path == "/companies" and not query.isdecimal() else ""
                self.respond_json(502, {"error": f"SEC 查询返回 HTTP {error.code}{detail}。"})
            except EdgarResponseError as error:
                self.respond_json(502, {"error": str(error)})
            except (OSError, ValueError, KeyError, TypeError):
                self.respond_json(502, {"error": "暂时无法读取 SEC 公司或年报目录。"})

        def selected_report(self, selection):
            if edgar is None:
                self.respond_json(503, {"error": "请配置 SEC_USER_AGENT 后重启服务，以打开所选年报。"})
                return None
            try:
                cik, accession, year = (selection[field] for field in ("cik", "id", "year"))
                if not (re.fullmatch(r"\d{10}", cik) and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
                        and (not year or re.fullmatch(r"(?:19|20)\d{2}", year))):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                self.respond_json(400, {"error": "请从年报列表选择一份报告。"})
                return None
            try:
                reports = edgar.annual_reports(cik, year, int(time() // 900))
            except (OSError, ValueError, KeyError, TypeError):
                self.respond_json(502, {"error": "无法核对这份报告的 SEC 申报记录。"})
                return None
            report = next((item for item in reports if item["id"] == accession), None)
            if report is None:
                self.respond_json(404, {"error": "未找到选中的年报，请重新选择。"})
            return report

        def do_POST(self):
            if not self.preview_authorized():
                return
            if self.path != "/ask" or self.headers.get("Origin") != origin:
                self.respond_json(403, {"error": "请从年报研究工具页面提交问题。"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                question = data["question"].strip()
                keywords = data.get("keywords", "").strip()
                if not question or len(question) > 1000 or len(keywords) > 150:
                    raise ValueError()
            except (ValueError, KeyError, TypeError, AttributeError):
                self.respond_json(400, {"error": "请输入 1 到 1000 字的问题，英文检索词最多 150 字。"})
                return
            if keywords and not re.search(r"[a-zA-Z]{2}", keywords):
                self.respond_json(400, {"error": "请填写英文检索词，或将该栏留空。"})
                return
            if "filing" in data:
                report = self.selected_report(data["filing"])
                if report:
                    self.answer_report(question, keywords, report)
                return
            if report_path is None:
                self.respond_json(400, {"error": "请先搜索公司并选择一份年报。"})
                return
            try:
                for answer_from_table in (cash_balance_answer, annual_margin_answer, revenue_mix_answer):
                    table_answer = answer_from_table(report_path, question)
                    if table_answer is not None:
                        self.respond_json(200, table_answer)
                        return
            except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
                self.respond_json(500, {"error": "无法核对年报表格中的数据。"})
                return
            clarification = profitability_clarification(question)
            if clarification is not None:
                self.respond_json(200, clarification)
                return
            if three_year_margin_question(question):
                try:
                    overview = revenue_overview(report_path, include_gross_margin=True)
                    margins = overview["gross_margin"]
                except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
                    self.respond_json(500, {"error": "无法核对分类收入表和毛利表。"})
                    return
                self.respond_json(200, three_year_margin_answer(margins, [overview["citation"], overview["gross_margin_citation"]]))
                return
            period_answer = report_period_answer(question)
            if period_answer is not None:
                self.respond_json(200, period_answer)
                return
            growth_year = business_growth_year(question)
            if growth_year is not None:
                try:
                    self.respond_json(200, business_growth_answer(revenue_overview(report_path), growth_year))
                except (OSError, ValueError, IndexError, ZeroDivisionError):
                    self.respond_json(500, {"error": "无法读取分类收入表。"})
                return
            sales_ranking = business_sales_ranking(question)
            if sales_ranking is not None:
                try:
                    self.respond_json(200, business_sales_answer(revenue_overview(report_path), sales_ranking))
                except (OSError, ValueError, IndexError, ZeroDivisionError):
                    self.respond_json(500, {"error": "无法读取分类收入表。"})
                return
            self.answer_report(question, keywords)

        def answer_report(self, question, keywords, report=None):
            if report is not None:
                period_answer = report_period_answer(question, report=report)
                if period_answer is not None:
                    self.respond_json(200, period_answer)
                    return
            if report and re.fullmatch(
                r"(?:请问\s*)?(?:(?:本|该|这一|当前|(?:19|20)[0-9]{2})\s*财年\s*(?:的\s*)?)?"
                r"主营业务收入\s*(?:是|为|有)?\s*多少[？?。]?",
                question,
            ):
                self.respond_json(200, {
                    "answer": (
                        "你想查这家公司整个财年的总收入，还是某项业务的收入？"
                        "查总收入，请问「本财年公司总收入（total revenue）是多少？」"
                        "查某项业务，请写出业务名称。"
                    ),
                    "citations": [],
                })
                return
            segment_profit_question = report and annual_segment_profit_question(question, report)
            if report and not segment_profit_question:
                clarification = profitability_clarification(question)
                if clarification is not None:
                    self.respond_json(200, clarification)
                    return
            sales_ranking = business_sales_ranking(
                question, default_year=(report["report_period_end"] or "")[:4],
            ) if report else None
            watch_question = (
                APPLE_WATCH_REVENUE.fullmatch(question)
                if report and report["id"] == APPLE_CATEGORY_FILING else None
            )
            buyback_question = report and report["id"] == APPLE_CATEGORY_FILING and re.fullmatch(
                r"(?:苹果|Apple)\s*(?:是不是\s*)?在\s*2025\s*年\s*5\s*月\s*1\s*日\s*"
                r"(?:已经|已)\s*回购了?\s*[\d,，]+\s*亿美元(?:的)?股票[？?。]?",
                question,
                re.I,
            )
            apple_category_filing = report and report["id"] == APPLE_CATEGORY_FILING
            net_income_ranking = apple_category_filing and re.fullmatch(
                r"(?:请问\s*)?(?:苹果|Apple)?\s*(?:哪项|哪个|哪块)\s*(?:业务|产品线)\s*"
                r"(?:最不赚钱|最不挣钱)\s*[？?，,。]?\s*按\s*(?:净利润|净利)\s*(?:计算|比较|排名)?[？?。]?",
                question,
                re.I,
            )
            growth_year = business_growth_year(question, default_year=(report["report_period_end"] or "")[:4]) if apple_category_filing else None
            aggregate_margin = apple_category_filing and three_year_margin_question(question)
            category_question = sales_ranking or watch_question or growth_year or aggregate_margin
            azure_growth = report and azure_annual_growth_question(question, report)
            if not keywords and not key and not (
                segment_profit_question or category_question or buyback_question or net_income_ranking or azure_growth
            ):
                self.respond_json(400, {"error": "检索预览需要英文检索词。开启 AI 问答后，可留空让模型生成。"})
                return

            if report:
                try:
                    html = edgar.report_html(report["source_url"])
                except HTTPError as error:
                    self.respond_json(502, {"error": f"SEC 年报正文返回 HTTP {error.code}。可以先打开年报原文，或稍后重试。"})
                    return
                except (OSError, ValueError):
                    self.respond_json(502, {"error": "暂时无法读取所选年报的 SEC 正文。"})
                    return
                if category_question:
                    try:
                        if not apple_category_filing:
                            raise ValueError("未适配这份年报的分类净销售额表。")
                        passages = filed_passages(html, report)
                        overview = category_sales_overview(html, passages, report=report)
                        if watch_question:
                            year = watch_question["year"] or report["report_period_end"][:4]
                            result = apple_watch_revenue_answer(overview, year)
                        elif sales_ranking:
                            result = business_sales_answer(overview, sales_ranking)
                        elif aggregate_margin:
                            for year in overview["years"]:
                                complete_category_sales(overview, year)
                            margins, citation = aggregate_gross_margin(html, passages, overview, report=report)
                            result = three_year_margin_answer(margins, [overview["citation"], citation])
                        else:
                            result = business_growth_answer(overview, growth_year)
                    except (ValueError, IndexError, KeyError, ZeroDivisionError):
                        detail = "暂无法确认 Apple Watch 的单独收入。" if watch_question else "暂无法给出排名。"
                        message = ("本次无法核对完整的分类净销售额表和毛利表，暂无法计算合计毛利率。"
                                   if aggregate_margin else "本次无法核对所选年报中的完整分类净销售额表，" + detail)
                        result = {"answer": message, "citations": []}
                    self.respond_json(200, result)
                    return
            stage = "生成英文检索词"
            try:
                passages = None
                if azure_growth:
                    result = azure_annual_growth_answer(filed_passages(html, report), report)
                    self.respond_json(200, result)
                    return
                if net_income_ranking:
                    result = apple_net_income_ranking_answer(filed_passages(html, report), report)
                    self.respond_json(200, result)
                    return
                if buyback_question:
                    result = apple_may_repurchase_answer(filed_passages(html, report), report)
                    if result is None:
                        result = {"answer": "本次无法核对 2025 年 5 月 1 日的股票回购脚注。", "citations": []}
                    self.respond_json(200, result)
                    return
                if segment_profit_question:
                    passages = filed_passages(html, report)
                    direct_answer = segment_profit_answer(passages, report)
                    if direct_answer is not None:
                        self.respond_json(200, direct_answer)
                        return
                    if not keywords:
                        keywords = "operating income by reportable segment"
                if not keywords:
                    keywords = request_keywords(question, key, report=report)
                try:
                    evidence = (
                        filing_evidence(html, report, keywords, question=question, passages=passages)
                        if report else retrieve_from_report(report_path, keywords, question=question)
                    )
                except (OSError, ValueError):
                    self.respond_json(500, {"error": "读取年报失败，请检查启动时使用的报告文件。"})
                    return
                if not evidence:
                    self.respond_json(200, {"answer": "没有找到匹配的材料。可以改写问题或填写英文检索词。", "citations": [], "keywords": keywords})
                    return
                if not key:
                    ids = " ".join(re.findall(r"^[^\n｜]+｜片段 (p\d+)", evidence, re.MULTILINE))
                    self.respond_json(200, {"answer": evidence, "citations": report_citations(ids, evidence), "preview": True, "keywords": keywords})
                    return
                stage = "根据年报证据生成回答"
                result = request_answer(question, evidence, key, web=True, report=report)
            except HTTPError as error:
                self.respond_json(502, {"error": f"{stage}时，模型接口返回 HTTP {error.code}。"})
                return
            except ValueError as error:
                detail = str(error) if str(error) == "模型未返回可用的英文检索词。" else "模型返回的内容无法读取。"
                self.respond_json(502, {"error": f"{stage}失败。{detail}"})
                return
            except (URLError, TimeoutError):
                self.respond_json(502, {"error": f"{stage}时，连接模型接口失败或超时。"})
                return
            answer = answer_text(result)
            truncated = answer_was_truncated(result)
            if not truncated and (result.get("status") != "completed" or not answer):
                self.respond_json(502, {"error": "模型未返回完整回答。"})
                return
            citations = report_citations(answer, evidence)
            if report and not citations and not truncated:
                answer = "这次没有找到可核实的原文出处。你可以换个问法，或打开选中的年报查阅。"
            if report:
                for citation in citations:
                    citation["label"] = f"{filing_label(report)} · {citation['passage_id']}"
            answer = format_web_answer(answer, citations)
            if truncated:
                answer = f"{answer}\n\n回答被截断。".strip()
            self.respond_json(200, {"answer": answer, "citations": citations, "keywords": keywords})

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="启用真实模型调用")
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8000"))
    parser.add_argument("--lan-ip", help="绑定本机的私有 IPv4 地址，供同一 Wi-Fi 内的设备试用")
    parser.add_argument("--report-html", type=Path, default=Path.home() / "Downloads" / "apple-2025.html")
    parser.add_argument("--company-index", type=Path, help="可选的本地 SEC company_tickers.json")
    args = parser.parse_args()
    public_origin = (os.environ.get("PUBLIC_ORIGIN") or os.environ.get("RENDER_EXTERNAL_URL", "")).strip().rstrip("/")
    username = os.environ.get("BASIC_AUTH_USERNAME")
    password = os.environ.get("BASIC_AUTH_PASSWORD")
    basic_auth = None
    if args.lan_ip:
        if public_origin:
            parser.error("--lan-ip 与 PUBLIC_ORIGIN 请分别使用。")
        try:
            address = IPv4Address(args.lan_ip)
        except ValueError:
            parser.error("--lan-ip 需要本机的私有 IPv4 地址。")
        private_networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        if not any(address in ip_network(network) for network in private_networks):
            parser.error("--lan-ip 需要本机的私有 IPv4 地址。")
    if public_origin:
        try:
            address = urlsplit(public_origin)
            valid_origin = (
                address.scheme == "https" and address.hostname
                and not (address.path or address.query or address.fragment or address.username)
                and not any(character.isspace() for character in public_origin)
                and address.port in (None, 443)
            )
        except ValueError:
            valid_origin = False
        if not valid_origin:
            parser.error("公开服务需要 HTTPS 的 PUBLIC_ORIGIN 或 RENDER_EXTERNAL_URL。")
        if not (username and username.strip() and password and password.strip()):
            parser.error("公开服务需要同时设置 BASIC_AUTH_USERNAME 和 BASIC_AUTH_PASSWORD。")
        if ":" in username:
            parser.error("BASIC_AUTH_USERNAME 不能包含冒号。")
        basic_auth = (username, password)
    elif not (username and username.strip() and password and password.strip()):
        print("本地模式未启用 Basic Auth。公开模式请设置 BASIC_AUTH_USERNAME 和 BASIC_AUTH_PASSWORD。",
              file=sys.stderr)
    report_path = args.report_html if args.report_html.is_file() else None
    if report_path:
        try:
            retrieve_from_report(report_path, "tariffs supply chain")
        except (OSError, ValueError) as error:
            print(f"Apple 演示样本无法读取：{error}", file=sys.stderr)
            report_path = None
    sec_user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if public_origin and not sec_user_agent:
        parser.error("线上试用需要 SEC_USER_AGENT。")
    edgar = EdgarClient(sec_user_agent, args.company_index) if sec_user_agent else None
    key = None
    if args.live:
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key and not public_origin:
            key = getpass.getpass("粘贴 API 密钥并按回车（输入不显示）：").strip()
        if not key:
            parser.exit(2, "请配置 OPENAI_API_KEY。\n")
    host = "0.0.0.0" if public_origin else args.lan_ip or "127.0.0.1"
    browser_origin = public_origin or f"http://{host}:{args.port}"
    handler = handler_for(
        report_path, key, args.port, edgar,
        public_origin=browser_origin, basic_auth=basic_auth,
    )
    with ThreadingHTTPServer((host, args.port), handler) as server:
        mode = "AI 问答" if key else "检索预览"
        print(f"{mode}已启动。请在浏览器打开 {browser_origin}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
