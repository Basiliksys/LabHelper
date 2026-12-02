from labdefense.answer_parser import parse_answer, verify_code_reference


def test_parse_two_tier_streaming_and_complete():
    partial = "Почуто: Що таке поліморфізм?\nСКАЖИ ЗАРАЗ: Це коли один інтерфейс працює з різними типами даних."
    p1 = parse_answer(partial)
    assert p1.is_structured is True
    assert "поліморфізм" in p1.heard
    assert "різними типами" in p1.say_now
    assert p1.add_more == ""

    full = (
        "Почуто: Як працює хеш-таблиця?\n"
        "СКАЖИ ЗАРАЗ: Вона перетворює ключ у індекс масиву через хеш-функцію.\n"
        "ДОДАТИ: Завдяки цьому пошук працює в середньому за O(1). Якщо ключі збігаються, це вирішується ланцюжками.\n"
        "УТОЧНЕННЯ: hash_map.py:42 — метод lookup"
    )
    p2 = parse_answer(full)
    assert p2.is_structured is True
    assert p2.heard == "Як працює хеш-таблиця?"
    assert "індекс масиву" in p2.say_now
    assert "O(1)" in p2.add_more
    assert "hash_map.py:42" in p2.reference


def test_parse_unstructured_fallback():
    plain = "Питання: Тест\nЗвичайна відповідь без маркерів."
    p = parse_answer(plain)
    assert p.is_structured is False
    assert p.raw_body == plain


def test_verify_code_reference_filters_hallucinations():
    ctx = (
        "=== [FILE] storage/models.py ===\n"
        "1: class Product:\n"
        "2:     pass\n"
    )
    assert verify_code_reference("storage/models.py:1 — клас Product", ctx) == "storage/models.py:1 — клас Product"
    assert verify_code_reference("models.py:2", ctx) == "models.py:2"
    # Non-existent line
    assert verify_code_reference("storage/models.py:99", ctx) == ""
    # Non-existent file
    assert verify_code_reference("fake_file.py:1", ctx) == ""
    # Empty context
    assert verify_code_reference("models.py:1", "") == ""
