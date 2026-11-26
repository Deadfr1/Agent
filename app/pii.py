import re


EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(r"(?<!\d)(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")
INN_RE = re.compile(r"\b(?:ИНН|INN)\s*[:=]?\s*\d{10}(?:\d{2})?\b", re.I)
KPP_RE = re.compile(r"\b(?:КПП|KPP)\s*[:=]?\s*\d{9}\b", re.I)
SECRET_RE = re.compile(
    r"\b(?:пароль|password|api[_ -]?key|secret|token)\b\s*[:=]\s*\S+",
    re.I,
)
LABELED_NAME_RE = re.compile(
    r"\b(?:меня зовут|ФИО|имя)\b\s*:?\s*[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+){1,2}",
    re.I,
)
COMPANY_RE = re.compile(
    r"\b(?:ООО|АО|ПАО|ОАО|ЗАО|ИП)\s+[«\"]?[А-ЯЁA-Z][^,\n;]*",
    re.I,
)
ADDRESS_RE = re.compile(
    r"\b(?:адрес|адрес доставки)\b\s*:?\s*[^,\n;]+(?:,\s*[^,\n;]+)*",
    re.I,
)


def mask_pii(text: str) -> str:
    if not text:
        return text
    result = text
    result = EMAIL_RE.sub("[EMAIL]", result)
    result = PHONE_RE.sub("[PHONE]", result)
    result = INN_RE.sub("[INN]", result)
    result = KPP_RE.sub("[KPP]", result)
    result = SECRET_RE.sub("[SECRET]", result)
    result = LABELED_NAME_RE.sub("[NAME]", result)
    result = COMPANY_RE.sub("[COMPANY]", result)
    result = ADDRESS_RE.sub("[ADDRESS]", result)
    return result


def prepare_llm_texts(texts: list[str]) -> list[str]:
    return [mask_pii(text) for text in texts]


def reject_unmasked_secrets(texts: list[str]) -> None:
    for text in texts:
        if EMAIL_RE.search(text):
            raise ValueError("Unmasked email in outbound payload")
        if PHONE_RE.search(text):
            raise ValueError("Unmasked phone in outbound payload")
        if INN_RE.search(text):
            raise ValueError("Unmasked INN in outbound payload")
        if KPP_RE.search(text):
            raise ValueError("Unmasked KPP in outbound payload")
        if SECRET_RE.search(text):
            raise ValueError("Unmasked secret in outbound payload")
