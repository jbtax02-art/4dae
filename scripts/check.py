"""국민연금공단 지사별 전화·팩스를 읽어 data/nps.json과 비교한다. 페이지는 고치지 않는다.
결과가 있으면 report.md를 만들고, 워크플로가 그 내용으로 이슈를 연다.
기준 갱신: python scripts/check.py --save"""
import concurrent.futures as cf, html, json, re, sys, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "data" / "nps.json"
URL = "https://www.nps.or.kr/pbcpgdnc/ognzprsn/getOHAG0015M1List.do?brofCd="
PHONE = re.compile(r"0\d{1,2}-\d{3,4}-\d{4}")

def read(code):
    for i in range(3):
        try:
            req = urllib.request.Request(URL + code, headers={"User-Agent": "Mozilla/5.0"})
            page = urllib.request.urlopen(req, timeout=40).read().decode("utf-8", "ignore")
            table = re.search(r"<table.*?</table>", page, re.S)
            found = sorted(set(PHONE.findall(html.unescape(re.sub("<[^>]+>", " ", table[0]))))) if table else []
            if found:
                return code, found
        except Exception as e:
            print(code, e)
        time.sleep(2 * (i + 1))
    return code, None

def main():
    base = json.loads(BASE.read_text(encoding="utf-8"))
    with cf.ThreadPoolExecutor(4) as ex:
        now = dict(ex.map(read, base))
    failed = [base[c]["name"] for c, v in now.items() if v is None]
    if "--save" in sys.argv:
        if failed:
            sys.exit(f"읽지 못한 지사가 있어 저장하지 않음: {failed}")
        for c, v in now.items():
            base[c]["numbers"] = v
        BASE.write_text(json.dumps(base, ensure_ascii=False, indent=1), encoding="utf-8")
        return print("기준 저장 완료")
    lines = []
    for c, v in now.items():
        if v is None:
            continue
        old = set(base[c]["numbers"]); gone, new = sorted(old - set(v)), sorted(set(v) - old)
        if gone or new:
            lines.append(f"- {base[c]['name']}: 없어진 번호 {', '.join(gone) or '없음'} / 새 번호 {', '.join(new) or '없음'} ([공단 페이지]({URL}{c}))")
    if failed:
        lines.append(f"- 읽지 못한 지사 {len(failed)}곳: {', '.join(failed)}. 공단 홈페이지 구조나 접속이 바뀌었을 수 있음")
    print("\n".join(lines) or f"변경 없음 ({len(base)}곳)")
    if lines:
        (ROOT / "report.md").write_text("국민연금 지사 번호를 확인하세요. 페이지는 자동으로 바뀌지 않습니다.\n\n" + "\n".join(lines), encoding="utf-8")

main()
