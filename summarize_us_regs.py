"""raw_us_regs.json을 읽어 Gemini로 문서마다 참고용 요약을 만듭니다.

실행 방법 (이 폴더에서):
    python3 fetch_us_regs.py
    python3 summarize_us_regs.py

API 키는 이 파일에 적지 않습니다. 같은 폴더의 .env 에만 둡니다.
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

MODEL = "gemini-3.5-flash-lite"
API_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
DISCLAIMER = "참고용 모니터링 요약이며 법률 자문이 아닙니다."
ALLOWED_TAGS = [
    "semiconductor",
    "robotics_machinery",
    "power_electrical",
    "auto_ev_parts",
]

HERE = Path(__file__).resolve().parent
ENV_PATH = HERE / ".env"
RAW_PATH = HERE / "raw_us_regs.json"
OUT_PATH = HERE / "summarized_us_regs.json"

SYSTEM_PROMPT = """당신은 미국 Federal Register 문서를 모니터링하는 실무 보조자입니다.
법률 자문을 하지 마세요. 모든 요약은 참고용 모니터링이며 법률 자문이 아닙니다.

규칙:
- 제공된 title, abstract, publication_date, type, agencies, comments_close_on, effective_on, html_url 에 적힌 사실만 사용하세요.
- abstract가 비어 있으면 규정 내용을 추측하지 마세요. 제목과 날짜, 기관만 말하고 본문은 원문 요약이 없다고 적으세요.
- 영향, 의무, 대상 기업을 원문에 없는 내용으로 확대하지 마세요.
- industry_tags 는 아래 네 값 중 원문이 그 산업을 실제로 다룰 때만 고르세요. 애매하면 넣지 말고 빈 배열로 두세요.
  semiconductor: 반도체, 칩, 웨이퍼, 반도체 제조장비
  robotics_machinery: 산업용 로봇, 공작기계, 제조 기계
  power_electrical: 전력, 송배전, 전기설비, 발전
  auto_ev_parts: 자동차, 전기차, 자동차 부품
- relevance:
  HIGH: 위 산업에 해당하는 한국 제조·장비·전력·반도체·자동차부품 기업의 미국 진출이나 미국 내 활동에, 원문이 직접적인 의무·금지·허가·기한을 밝힌 경우만.
  MEDIUM: 그 산업과 관련은 있으나, 직접 의무가 아니라 의견 제출 기회나 간접 영향만 원문에 있는 경우.
  LOW: 위 산업과 직접 관련이 없거나, 원문만으로 그런 기업에 대한 조치를 알 수 없는 경우. 태그가 없으면 반드시 LOW.
- title_ko: 영어 제목의 한국어 번역. 새 정보를 더하지 마세요.
- summary_ko: 문자열 3개.
  1) 무엇이 바뀌거나 공지되는지. 원문에 없으면 그렇다고 적으세요.
  2) 시행일(effective_on)과 의견 마감일(comments_close_on). 없으면 없음이라고 적으세요.
  3) 한국 진출 제조 기업이 원문 기준으로 확인할 점. 직접 영향이 없으면 이번 문서만으로는 확인할 수 없다고 적으세요.
- summary_en: 문자열 2개. 1) 무엇에 대한 문서인지 2) 날짜와 실무상 확인할 점. 역시 원문 밖 사실은 넣지 마세요.
"""

RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "industry_tags": {
            "type": "array",
            "items": {"type": "string", "enum": ALLOWED_TAGS},
        },
        "relevance": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW"]},
        "title_ko": {"type": "string"},
        "summary_ko": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3,
            "items": {"type": "string"},
        },
        "summary_en": {
            "type": "array",
            "minItems": 2,
            "maxItems": 2,
            "items": {"type": "string"},
        },
    },
    "required": [
        "industry_tags",
        "relevance",
        "title_ko",
        "summary_ko",
        "summary_en",
    ],
}


def load_env(path: Path) -> dict[str, str]:
    """`.env` 의 KEY=VALUE 줄을 읽습니다. 값에 따옴표가 있으면 벗겨 냅니다."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def read_api_key() -> str:
    key = load_env(ENV_PATH).get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    sys.exit(
        "Gemini API 키가 없습니다.\n"
        f"1. {ENV_PATH} 파일을 엽니다.\n"
        "2. GEMINI_API_KEY= 의 등호 오른쪽에 키를 붙여 넣고 저장합니다.\n"
        "   따옴표는 넣지 마세요. 예: GEMINI_API_KEY=여기에키\n"
        "3. 키는 https://aistudio.google.com/apikey 에서 만들 수 있습니다."
    )


def agency_names(agencies) -> list[str]:
    names = []
    for agency in agencies or []:
        if isinstance(agency, dict):
            name = agency.get("name") or agency.get("raw_name")
            if name:
                names.append(name)
        elif agency:
            names.append(str(agency))
    return names


def source_view(doc: dict) -> dict:
    """모델에게 넘길 원문 사실만 고릅니다."""
    return {
        "publication_date": doc.get("publication_date"),
        "type": doc.get("type"),
        "agencies": agency_names(doc.get("agencies")),
        "title": doc.get("title"),
        "abstract": doc.get("abstract"),
        "comments_close_on": doc.get("comments_close_on"),
        "effective_on": doc.get("effective_on"),
        "html_url": doc.get("html_url"),
    }


def as_lines(value, count: int, label: str) -> list[str]:
    if isinstance(value, str):
        lines = [line.strip() for line in value.splitlines() if line.strip()]
    elif isinstance(value, list):
        lines = [str(line).strip() for line in value if str(line).strip()]
    else:
        lines = []
    if len(lines) != count:
        raise ValueError(f"{label}은 {count}줄이어야 합니다. 받은 줄 수: {len(lines)}")
    return lines


def normalize_analysis(parsed: dict) -> dict:
    if not isinstance(parsed, dict):
        raise ValueError("모델 응답이 JSON 객체가 아닙니다.")
    tags = []
    for tag in parsed.get("industry_tags") or []:
        if tag in ALLOWED_TAGS and tag not in tags:
            tags.append(tag)
    relevance = parsed.get("relevance")
    if relevance not in {"HIGH", "MEDIUM", "LOW"}:
        raise ValueError(f"relevance 값이 올바르지 않습니다: {relevance}")
    if relevance in {"HIGH", "MEDIUM"} and not tags:
        relevance = "LOW"
    title = parsed.get("title_ko")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title_ko 가 비어 있습니다.")
    return {
        "industry_tags": tags,
        "relevance": relevance,
        "title_ko": title.strip(),
        "summary_ko": as_lines(parsed.get("summary_ko"), 3, "summary_ko"),
        "summary_en": as_lines(parsed.get("summary_en"), 2, "summary_en"),
    }


def response_text(payload: dict) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        feedback = payload.get("promptFeedback") or {}
        raise ValueError(f"모델이 본문을 반환하지 않았습니다: {feedback}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    texts = []
    for part in parts:
        if part.get("thought"):
            continue
        text = part.get("text")
        if text:
            texts.append(text)
    if not texts:
        raise ValueError("모델 응답에 텍스트가 없습니다.")
    return "\n".join(texts).strip()


def parse_json_text(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[: cleaned.rfind("```")]
    return json.loads(cleaned.strip())


def gemini_error_message(status: int, body: str, api_key: str) -> str:
    safe_body = body.replace(api_key, "[숨김]")
    message = safe_body
    try:
        parsed = json.loads(safe_body)
        message = (parsed.get("error") or {}).get("message") or safe_body
    except json.JSONDecodeError:
        pass
    if status in {400, 401, 403}:
        hint = " .env 의 GEMINI_API_KEY 가 맞는지, AI Studio에서 방금 만든 키인지 확인해 주세요."
    elif status == 429:
        hint = " 요청이 너무 많습니다. 잠시 뒤 같은 명령을 다시 실행해 주세요."
    else:
        hint = ""
    return f"Gemini API 오류 (HTTP {status}): {message}{hint}"


def ask_gemini(api_key: str, doc: dict) -> dict:
    user_text = (
        "아래 문서 한 건만 보고 JSON을 작성하세요. "
        "원문에 없는 사실은 넣지 마세요.\n\n"
        + json.dumps(source_view(doc), ensure_ascii=False, indent=2)
    )
    request_body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": RESPONSE_SCHEMA,
            "maxOutputTokens": 2048,
        },
    }
    raw = json.dumps(request_body).encode("utf-8")
    request = urllib.request.Request(
        API_URL,
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        sys.exit(gemini_error_message(error.code, detail, api_key))
    parsed = parse_json_text(response_text(payload))
    return normalize_analysis(parsed)


def load_documents() -> list[dict]:
    if not RAW_PATH.is_file():
        sys.exit(
            f"{RAW_PATH.name} 파일이 없습니다.\n"
            "먼저 이 폴더에서 python3 fetch_us_regs.py 를 실행하세요."
        )
    payload = json.loads(RAW_PATH.read_text(encoding="utf-8"))
    documents = payload if isinstance(payload, list) else (payload.get("results") or [])
    if not documents:
        sys.exit(f"{RAW_PATH.name} 안에 문서가 없습니다. fetch_us_regs.py 를 다시 실행하세요.")
    return documents


def main() -> None:
    api_key = read_api_key()
    documents = load_documents()
    print(DISCLAIMER)
    print(f"Gemini({MODEL})로 {len(documents)}건을 요약합니다.")
    print("원문의 제목, 요약, 날짜, 기관에 있는 내용만 사용합니다.")
    print()

    summarized = []
    for index, doc in enumerate(documents, start=1):
        title = doc.get("title") or "(제목 없음)"
        print(f"[{index}/{len(documents)}] 분석 중: {title}")
        try:
            analysis = ask_gemini(api_key, doc)
        except (ValueError, json.JSONDecodeError, urllib.error.URLError) as error:
            sys.exit(f"{index}번 문서 분석에 실패했습니다: {error}")
        summarized.append({**source_view(doc), **analysis})
        tags = ", ".join(analysis["industry_tags"]) or "(없음)"
        print(f"    관련도: {analysis['relevance']}  |  산업: {tags}")
        print(f"    제목: {analysis['title_ko']}")
        for line in analysis["summary_ko"]:
            print(f"    - {line}")
        print()

    output = {
        "disclaimer": DISCLAIMER,
        "note": "각 요약은 Federal Register 원문의 제목, abstract, 날짜, 기관, 링크에 있는 사실만 옮긴 것입니다.",
        "model": MODEL,
        "source_file": RAW_PATH.name,
        "documents": summarized,
    }
    OUT_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"저장 완료: {OUT_PATH}")


if __name__ == "__main__":
    main()
