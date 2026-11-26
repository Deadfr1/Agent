import pytest

from app.pii import mask_pii, prepare_llm_texts, reject_unmasked_secrets


def test_masks_common_pii_but_keeps_product_context():
    text = (
        "Меня зовут Иван Иванов, ООО Ромашка, ИНН 7701234567 КПП 770101001, "
        "адрес Москва, улица Ленина 1, email ivan@example.ru, "
        "телефон +7 (999) 123-45-67, пароль: secret123"
    )
    masked = mask_pii(text)
    assert "ivan@example.ru" not in masked
    assert "7701234567" not in masked
    assert "770101001" not in masked
    assert "secret123" not in masked
    product_text = mask_pii("Нужен Microsoft 365, 5 лицензий")
    assert "Microsoft 365" in product_text
    assert "5 лицензий" in product_text


def test_masks_pii_in_previous_turn():
    texts = prepare_llm_texts(
        ["Моя почта first@example.ru", "Нужна лицензия Microsoft 365"]
    )
    assert "first@example.ru" not in texts[0]
    assert "Microsoft 365" in texts[1]


@pytest.mark.parametrize(
    "text",
    [
        "ivan@example.ru",
        "+7 999 123-45-67",
        "ИНН 7701234567",
        "KPP=770101001",
        "api_key=sk-test-secret",
    ],
)
def test_outbound_payload_rejects_unmasked_pii(text):
    with pytest.raises(ValueError):
        reject_unmasked_secrets([text])
