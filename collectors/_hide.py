"""오류 문구에서 API 키 가리기 (DART·EDINET은 키를 주소에 넣어 보내서 requests 오류 문구에 키가 섞인다)."""
from urllib.parse import quote, quote_plus

import requests


def hide_key(error: requests.RequestException, key: str) -> requests.RequestException:
    """종류와 응답은 그대로 두고 문구의 키만 가린 새 오류. `raise hide_key(e, key) from None`으로 써야 원래 오류가 함께 찍히지 않는다."""
    text = str(error)
    for form in {key, quote(key, safe=""), quote_plus(key)}:
        text = text.replace(form, "<키>")
    return type(error)(text, response=error.response)
