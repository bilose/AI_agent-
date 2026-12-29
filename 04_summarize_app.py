##### 기본 정보 불러오기 #####
import io
import zipfile
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import streamlit as st
from google import genai
from google.genai import types

# 사용할 Gemini 모델 (바꾸고 싶으면 이 줄만 수정)
MODEL_NAME = "gemini-3.5-flash-lite"

# 첨부할 수 있는 파일 종류
# - PDF, 이미지: Gemini가 파일을 직접 읽습니다.
# - 워드, 한글, 텍스트: 글자만 뽑아서 보냅니다.
GEMINI_FILES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
TEXT_FILES = [".txt", ".md", ".csv"]
FILE_TYPES = [*GEMINI_FILES, ".docx", ".hwpx", *TEXT_FILES]

# 파일 크기 제한 (MB)
MAX_FILE_MB = 50
MAX_IMAGE_MB = 14

# 모든 요약이 함께 쓰는 규칙
RULES = """
# 역할
너는 한국어 글을 핵심만 간결하게 요약하는 전문가야.

# 규칙
- 중복 내용은 생략, 다만 중복된 내용은 그만큼 비중을 더 두기
- 사례, 예시보다는 개념, 주장 중심으로 요약
- 3줄의 불릿 포인트 형식
- 각 줄은 1문장 이내
- 원문이 외국어여도 한국어로 요약
"""


##### 기능 구현 함수 #####
def summarize_text(text, apikey):
    """입력한 글을 요약합니다."""
    client = genai.Client(api_key=apikey)
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=f"{RULES}\n# 입력 글\n{text}",
    )
    return response.text


def summarize_webpage(url, apikey):
    """웹페이지(또는 PDF) 링크를 Gemini가 직접 열어 읽고 요약합니다."""
    client = genai.Client(api_key=apikey)
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=(
            f"{RULES}\n# 요약할 링크\n{url}\n\n"
            "위 링크를 열어 본문을 읽고 요약해줘. 메뉴, 광고, 댓글은 제외해."
        ),
        config=types.GenerateContentConfig(
            tools=[types.Tool(url_context=types.UrlContext())]
        ),
    )
    # 페이지를 실제로 읽었는지 확인합니다. (못 읽고 지어낸 요약을 막기 위함)
    check_page_was_read(response)
    return response.text


def check_page_was_read(response):
    """링크를 읽지 못했으면 에러를 발생시킵니다."""
    candidates = response.candidates or []
    metadata = candidates[0].url_context_metadata if candidates else None
    pages = (metadata.url_metadata if metadata else None) or []
    statuses = [page.url_retrieval_status for page in pages]

    if types.UrlRetrievalStatus.URL_RETRIEVAL_STATUS_SUCCESS in statuses:
        return
    if types.UrlRetrievalStatus.URL_RETRIEVAL_STATUS_PAYWALL in statuses:
        raise ValueError("유료 구독이 필요한 페이지라 읽을 수 없습니다.")
    raise ValueError(
        "링크의 내용을 읽지 못했습니다. 본문을 복사해 '글 요약' 탭에 붙여넣어 주세요."
    )


def summarize_youtube(url, apikey):
    """공개된 유튜브 영상을 요약합니다."""
    client = genai.Client(api_key=apikey)
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=types.Content(
            role="user",
            parts=[
                types.Part(file_data=types.FileData(file_uri=url)),
                types.Part(text=f"{RULES}\n위 영상의 내용을 요약해줘."),
            ],
        ),
    )
    return response.text


def summarize_file(file, apikey):
    """첨부한 파일을 요약합니다."""
    extension = Path(file.name).suffix.lower()
    data = file.getvalue()

    limit = MAX_IMAGE_MB if extension in GEMINI_FILES and extension != ".pdf" else MAX_FILE_MB
    if len(data) > limit * 1024 * 1024:
        raise ValueError(f"파일이 너무 큽니다. {limit}MB 이하 파일만 가능합니다.")

    # 워드, 한글, 텍스트 파일은 글자를 뽑아서 글 요약과 똑같이 처리합니다.
    if extension not in GEMINI_FILES:
        text = extract_text(data, extension)
        if not text.strip():
            raise ValueError("파일에서 글자를 찾지 못했습니다. PDF로 저장해서 첨부해 보세요.")
        return summarize_text(text, apikey)

    # PDF와 이미지는 파일 그대로 보냅니다.
    client = genai.Client(api_key=apikey)
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=[
            types.Part.from_bytes(data=data, mime_type=GEMINI_FILES[extension]),
            f"{RULES}\n첨부한 파일의 내용을 요약해줘.",
        ],
    )
    return response.text


def extract_text(data, extension):
    """워드(.docx), 한글(.hwpx), 텍스트 파일에서 글자를 뽑습니다."""
    if extension in TEXT_FILES:
        for encoding in ("utf-8-sig", "cp949"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise ValueError("글자 형식을 알 수 없습니다. UTF-8로 저장해서 다시 첨부해 주세요.")

    # docx와 hwpx는 XML 문서를 묶어 놓은 압축 파일입니다.
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if extension == ".docx":
                names = ["word/document.xml"]
            else:
                names = [
                    name
                    for name in archive.namelist()
                    if name.startswith("Contents/section") and name.endswith(".xml")
                ]
                # section10이 section2보다 뒤에 오도록 번호순으로 정렬합니다.
                names.sort(key=lambda name: (len(name), name))
            return "\n".join(
                xml_to_text(ElementTree.fromstring(archive.read(name))) for name in names
            )
    except (zipfile.BadZipFile, KeyError, RuntimeError, ElementTree.ParseError):
        raise ValueError(
            "파일을 열 수 없습니다. 암호가 걸려 있거나 손상된 파일인지 확인해 주세요."
        ) from None


def xml_to_text(element):
    """XML에서 본문 글자만 모읍니다. 문단(p)마다 줄을 바꿉니다."""
    tag = element.tag.split("}")[-1]
    if tag == "Fallback":  # 워드 글상자의 중복 내용은 건너뜁니다.
        return ""
    if tag == "t":
        return "".join(element.itertext())
    if tag in ("tab", "br"):
        return " "
    text = "".join(xml_to_text(child) for child in element)
    return text + "\n" if tag == "p" else text


def normalize_url(url):
    """주소를 정리합니다. 올바른 주소가 아니면 None을 반환합니다."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or "." not in host or " " in url:
        return None
    return url


def is_youtube(url):
    host = urlparse(url).hostname or ""
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def show_summary(summarize, content, apikey):
    """요약 함수를 실행하고 결과나 에러를 화면에 보여줍니다."""
    try:
        with st.spinner("요약 중입니다..."):
            result = summarize(content, apikey)
        if result:
            st.info(result)
        else:
            st.warning("모델이 빈 응답을 보냈습니다. 다시 시도해 주세요.")
    except Exception as e:
        st.error(f"요약 작업 중 에러가 발생했습니다: {e}")


##### 메인 함수 #####
def main():
    st.set_page_config(page_title="요약 프로그램")

    # 사이드바 - API 키 입력
    with st.sidebar:
        apikey = st.text_input(
            label="GEMINI API 키",
            placeholder="Enter Your API Key",
            value="",
            type="password",
        ).strip()

    st.header("📃 요약 프로그램")
    st.markdown("---")

    text_tab, link_tab, file_tab = st.tabs(["글 요약", "링크 요약", "파일 요약"])

    with text_tab:
        text = st.text_area("요약 할 글을 입력하세요")
        if st.button("요약", key="text_button"):
            if not apikey:
                st.info("API 키를 입력하세요")
            elif not text.strip():
                st.warning("요약할 글을 입력하세요")
            else:
                show_summary(summarize_text, text, apikey)

    with link_tab:
        link = st.text_input(
            "요약 할 링크를 입력하세요",
            placeholder="https://... (뉴스, 블로그, PDF, 유튜브)",
        )
        if st.button("링크 요약", key="link_button"):
            url = normalize_url(link)
            if not apikey:
                st.info("API 키를 입력하세요")
            elif not link.strip():
                st.warning("요약할 링크를 입력하세요")
            elif url is None:
                st.warning("올바른 링크 주소가 아닙니다")
            elif is_youtube(url):
                show_summary(summarize_youtube, url, apikey)
            else:
                show_summary(summarize_webpage, url, apikey)

    with file_tab:
        file = st.file_uploader(
            "요약 할 파일을 첨부하세요",
            type=FILE_TYPES,
            help="구버전 한글(.hwp), 워드(.doc) 파일은 .hwpx, .docx 또는 PDF로 저장해서 첨부하세요.",
        )
        if st.button("파일 요약", key="file_button"):
            if not apikey:
                st.info("API 키를 입력하세요")
            elif file is None:
                st.warning("요약할 파일을 첨부하세요")
            else:
                show_summary(summarize_file, file, apikey)


if __name__ == "__main__":
    main()