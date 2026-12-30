"""공단 홈페이지 번호를 읽어 index.html에 반영한다.

- 국민연금, 건강보험: 여기서 공단 홈페이지를 직접 읽는다.
- 근로복지공단: 해외 서버 접속을 막아서, 국내에서 읽어 올린 data/comwel.json을 쓴다.
지금 번호가 공단 표의 해당 업무에 남아 있으면 그대로 두고, 사라졌을 때만 바꾼다.
결과가 있으면 report.md를 만들고, 워크플로가 그 내용으로 이슈를 연다."""
import ast, concurrent.futures as cf, datetime, http.cookiejar, json, re, sys, time
import urllib.parse, urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"
COMWEL = ROOT / "data" / "comwel.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
      "Accept-Language": "ko-KR,ko;q=0.9"}
PHONE = re.compile(r"0\d{1,3}-\d{3,4}-\d{4}")
NPS_URL = "https://www.nps.or.kr/pbcpgdnc/ognzprsn/getOHAG0015M1List.do?brofCd="
NHIS = "https://www.nhis.or.kr"
# 한 기관에서 이 비율보다 많은 지사가 바뀌면 홈페이지 구조가 바뀐 것으로 보고 반영하지 않는다
LIMIT = 0.25


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self.ids, self.forms = [], {}, {}
        self.cell = self.form = self.select = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            if not self.tables:
                self.tables.append([])
            self.tables[-1].append([])
        elif tag in ("td", "th") and self.tables and self.tables[-1]:
            self.cell = []
            self.tables[-1][-1].append(self.cell)
        elif tag == "form":
            self.form = self.forms.setdefault(a.get("id") or "", [])
        elif tag == "input":
            if a.get("id"):
                self.ids[a["id"]] = a.get("value") or ""
            kind = (a.get("type") or "text").lower()
            if self.form is not None and a.get("name") and kind not in ("submit", "button", "reset", "image", "file"):
                if kind not in ("checkbox", "radio") or "checked" in a:
                    self.form.append([a["name"], a.get("value") or ""])
        elif tag == "select" and self.form is not None and a.get("name"):
            self.select = [a["name"], None]
            self.form.append(self.select)
        elif tag == "option" and self.select is not None:
            if self.select[1] is None or "selected" in a:
                self.select[1] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "form":
            self.form = None
        elif tag == "select":
            self.select = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def rows(self):
        return [[" ".join("".join(c).split()) for c in r] for t in self.tables for r in t]


def parse(text):
    p = Page()
    p.feed(text)
    return p


def fetch(url, opener=None, data=None, headers=None):
    for i in range(3):
        try:
            req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
            res = (opener.open if opener else urllib.request.urlopen)(req, timeout=40)
            return res.read().decode("utf-8", "ignore")
        except Exception:
            if i == 2:
                raise
            time.sleep(2 * (i + 1))


# ---------- 국민연금 ----------
def nps_rows(code):
    tables = parse(fetch(NPS_URL + code)).tables
    return [[" ".join("".join(c).split()) for c in r] for r in tables[0]] if tables else []


def nps_apply(value, rows):
    """value = [전화, 팩스, 부서명, 지사코드]"""
    row = next((r for r in rows if len(r) >= 4 and r[0] == value[2]), None)
    if not row:
        return None
    new = list(value)
    for k, col in ((0, 1), (1, 3)):
        nums = PHONE.findall(row[col])
        if value[k] and value[k] not in nums:
            new[k] = nums[0] if nums else ""
    return new


# ---------- 건강보험 ----------
def nhis_rows(path):
    """지사 직원표 전체: [팀, 직위, 담당업무, 전화, 팩스]"""
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    form = parse(fetch(NHIS + path, op)).forms.get("tbnsaa01VO")
    if not form:
        return []
    rows, total, n = [], 1, 1
    while n <= min(total, 30):
        body = urllib.parse.urlencode([(k, str(n) if k == "pageIndex" else "100" if k == "recordCountPerPage" else (v or "")) for k, v in form]).encode()
        page = parse(fetch(NHIS + "/nhis/about/retrieveBranchDeptInfoAjax.do", op, body, {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest", "Referer": NHIS + path}))
        total = int(page.ids.get("totalPageCount") or 1)
        rows += [r for r in page.rows() if len(r) >= 5]
        n += 1
    return rows


RELATED = re.compile(r"자격|부과|보험료 ?조정|사업장 ?(적용|지도)|4대\s*(사회)?\s*보험")
TEL_RULES = {
    0: [r"가입자 ?자격관리 ?\(직장\)", r"자격, ?부과관리 ?\(직장\)", r"사업장 적용", r"4대\s*사회보험 (가입자 자격관리|관련 사업장)"],
    2: [r"보험료 부과, 고지, 정산 ?\(직장\)", r"보험료 조정 ?\(직장\)", r"자격, ?부과관리 ?\(직장\)"],
}


def pick_tel(rows, k):
    for rule in TEL_RULES[k]:
        for r in rows:
            if re.search(rule, r[2]) and PHONE.fullmatch(r[3]):
                return r[3]
    return ""


def pick_fax(rows, k, tel):
    """담당자 본인 팩스, 없으면 자격·부과 부서 총괄 팩스, 그다음 같은 업무 담당 팩스"""
    groups = [
        [r for r in rows if tel and r[3] == tel and RELATED.search(r[2])],
        [r for r in rows if re.search(r"(자격|부과)[가-힣0-9]*\s*총괄", r[2])],
        [r for rule in TEL_RULES[k] for r in rows if re.search(rule, r[2])],
    ]
    for group in groups:
        for r in group:
            if PHONE.fullmatch(r[4]):
                return r[4]
    return ""


def nhis_apply(value, rows):
    """value = [자격전화, 자격팩스, 보험료전화, 보험료팩스, 주소]"""
    if not rows:
        return None
    new = list(value)
    for k in range(4):
        col = 4 if k % 2 else 3
        if value[k] and not any(r[col] == value[k] and RELATED.search(r[2]) for r in rows):
            base = 0 if k < 2 else 2
            new[k] = pick_fax(rows, base, new[base]) if k % 2 else pick_tel(rows, base)
    # 전화나 팩스 칸이 통째로 비면 같은 지사의 직장·사업장 담당 번호로 채운다
    if not new[0] and not new[2]:
        new[0] = pick_tel(rows, 0) or pick_tel(rows, 2)
    if not new[1] and not new[3]:
        new[1] = pick_fax(rows, 0, new[0]) or pick_fax(rows, 2, new[2])
    if new != value and new[3] == new[1]:
        new[3] = ""
    return new


# ---------- 근로복지공단 ----------
CHIEF = re.compile(r"(부서|업무|가입지원\d?부)\s*(업무)?\s*총괄")


def comwel_apply(value, office):
    """value = [글번호, 문자수신번호, [[부번호, 총괄전화, [[팩스, 설명], ...]], ...]]"""
    if not office:
        return None
    article, mobile, depts = value
    found = [office["depts"].get(f"가입지원{d[0]}부") for d in depts]
    if not all(found):
        return None
    if mobile:
        mobile = office["mo"].get(f"가입지원{depts[0][0]}부", mobile)
    out = []
    for (num, tel, faxes), info in zip(depts, found):
        if tel not in info["chief"] and (info["chief"] or tel not in info["tels"]):
            tel = (info["chief"] or info["tels"] or [""])[0]
        listed = PHONE.findall(info["fax"])
        if listed and any(f[0] not in listed for f in faxes):
            # 같은 부서가 두 줄인 지사는 다른 줄이 이미 쓰는 번호를 빼고 다시 만든다
            seen = {f[0] for n2, _, other in depts if n2 == num and other is not faxes for f in other}
            faxes = []
            for number, label in re.findall(r"(0\d{1,3}-\d{3,4}-\d{4})\s*(?:\(([^)]*)\))?", info["fax"]):
                if number not in seen:
                    seen.add(number)
                    label = {"징수": "보험료 부과", "피보험자": "피보험자(취득·상실)"}.get(label, label)
                    faxes.append([number, label])
        out.append([num, tel, faxes])
    return [article, mobile, out]


def jeonju_apply(entry, rows):
    """entry = [전화, 구분, '동 목록', '읍면 목록'], rows = [[전화, 담당구역 설명]]"""
    keys = [re.sub(r"^[동서](?=..동$)", "", k) for k in (entry[2] + " " + entry[3]).split()]
    score = lambda desc: sum(k in desc for k in keys) / len(keys)
    if any(tel == entry[0] and score(desc) >= 0.5 for tel, desc in rows):
        return entry[0]
    best = max(rows, key=lambda r: score(r[1]), default=None)
    return best[0] if best and score(best[1]) >= 0.5 else None


# ---------- 실행 ----------
def read_all(keys, reader):
    out = {}
    with cf.ThreadPoolExecutor(4) as ex:
        jobs = {ex.submit(reader, v): k for k, v in keys.items()}
        for job in cf.as_completed(jobs):
            try:
                out[jobs[job]] = job.result()
            except Exception as e:
                print(jobs[job], e)
                out[jobs[job]] = []
    return out


def update_group(title, table, pages, apply, report):
    changes, failed = {}, []
    for name, value in table.items():
        new = apply(value, pages.get(name))
        if new is None:
            failed.append(name)
        elif new != value:
            changes[name] = new
    if failed:
        report.append(f"- {title}: 읽지 못해 그대로 둔 곳 {len(failed)}곳 ({', '.join(failed[:20])})")
    if len(changes) > max(5, len(table) * LIMIT):
        report.append(f"- {title}: {len(changes)}곳이 한꺼번에 달라져 반영하지 않았습니다. 공단 홈페이지 구조를 확인하세요.")
        return False
    for name, new in changes.items():
        nums = lambda v: set(PHONE.findall(json.dumps(v, ensure_ascii=False)))
        gone, added = sorted(nums(table[name]) - nums(new)), sorted(nums(new) - nums(table[name]))
        report.append(f"- {title} {name}: {', '.join(gone) or '없음'} → {', '.join(added) or '없음'} (반영함)")
        table[name] = new
    return len(failed) <= len(table) * LIMIT


def korean(day):
    d = datetime.date.fromisoformat(day)
    return f"{d.year}년 {d.month}월 {d.day}일"


def main():
    text = INDEX.read_text(encoding="utf-8")
    g_line = re.search(r"^const G=(.*);$", text, re.M)
    G = json.loads(g_line.group(1))
    z_src = re.search(r"^const Z=.*?\];(?=\nconst \$=)", text, re.M | re.S).group(0)
    Z = ast.literal_eval(z_src[len("const Z="):-1])
    today = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=9)).date().isoformat()
    state = dict(re.findall(r'data-(nps|nhis|comwel)="([\d-]+)"', text))
    report = []

    nps_pages = read_all({n: v[3] for n, v in G["N"].items()}, nps_rows)
    if update_group("국민연금", G["N"], nps_pages, nps_apply, report):
        state["nps"] = today
    nhis_pages = read_all({n: v[4] for n, v in G["H"].items()}, nhis_rows)
    if update_group("건강보험", G["H"], nhis_pages, nhis_apply, report):
        state["nhis"] = today

    snap = json.loads(COMWEL.read_text(encoding="utf-8"))
    if update_group("근로복지공단", G["W"], snap["offices"], comwel_apply, report):
        state["comwel"] = snap["checked"]
    for entry in Z:
        tel = jeonju_apply(entry, snap["jeonju"])
        if tel is None:
            report.append(f"- 전주·완주 담당자 {entry[0]} ({entry[2]} {entry[3]}): 담당 구역이 바뀐 것 같습니다. 직접 확인하세요.")
        elif tel != entry[0]:
            report.append(f"- 전주·완주 담당자 ({entry[2]} {entry[3]}): {entry[0]} → {tel} (반영함)")
            z_src = z_src.replace(f"'{entry[0]}'", f"'{tel}'")
    old = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(snap["checked"])).days
    if old > 21:
        report.append(f"- 근로복지공단 자료가 {old}일째 갱신되지 않았습니다. PC의 주간 확인이 멈췄는지 보세요.")

    text = re.sub(r"^const Z=.*?\];(?=\nconst \$=)", lambda _: z_src, text, flags=re.M | re.S)
    line = "const G=" + json.dumps(G, ensure_ascii=False, separators=(",", ":")) + ";"
    text = re.sub(r"^const G=.*;$", lambda _: line, text, flags=re.M)
    names = (("nps", "국민연금"), ("nhis", "건강보험"), ("comwel", "근로복지공단"))
    last = (korean(today) if len(set(state.values())) == 1 and state["nps"] == today
            else ", ".join(f"{t} {korean(state[k])}" for k, t in names))
    note = (f'<p id="chk" data-nps="{state["nps"]}" data-nhis="{state["nhis"]}" data-comwel="{state["comwel"]}">'
            f'매주 공단 홈페이지와 자동으로 대조해 바뀐 번호를 반영합니다. <br>마지막 확인: {last}</p>')
    text, n = re.subn(r'<p id="chk".*?</p>', lambda _: note, text, flags=re.S)
    if n != 1:
        sys.exit("index.html에서 확인일 문단을 찾지 못함")
    INDEX.write_text(text, encoding="utf-8", newline="\n")

    print("\n".join(report) or "변경 없음")
    if report:
        (ROOT / "report.md").write_text("공단 번호 자동 확인 결과입니다.\n\n" + "\n".join(report), encoding="utf-8")


if __name__ == "__main__":
    main()
