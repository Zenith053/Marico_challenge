import re

import pytest

from agent import instructions
from sales_brain import settings
from sales_brain.data import load


@pytest.fixture(scope="module")
def data():
    return load()


def callable_shops(data):
    return [shop.id for shop in data.retailers.values() if not shop.do_not_call]


def section(text, title):
    return text.split(f"## {title}\n")[1].split("\n\n")[0]


def test_friends_provisions_gets_its_own_suggestions(data):
    text = instructions.for_shop(data, "R003")
    assert "Shop: Friends Provisions, Delhi" in text
    assert "Preferred language: Hindi" in text
    first = section(text, "Suggest first")
    assert "Parachute Coconut Oil: 500 ml (P001), likely low, suggest 11" in first
    assert "Saffola Honey: 500 g (P019), the shopkeeper decides, 8 only if they ask" in section(text, "Mention next")
    assert "Livon Serum 50 ml (P013)" in section(text, "New product")


def test_the_rules_come_first_and_are_the_same_for_every_shop(data):
    assert all(instructions.for_shop(data, shop).startswith(instructions.rules()) for shop in callable_shops(data))


def test_a_voice_call_is_written_in_its_own_script(data):
    typed, spoken = (instructions.for_shop(data, "R003", voice=voice) for voice in (False, True))
    assert "in English letters, for example" in typed and "Devanagari" not in typed
    assert "Hindi in\n  Devanagari" in spoken and "in English letters, for example" not in spoken
    assert "{writing}" not in typed + spoken


def test_every_product_is_listed_with_this_shops_price_and_stock(data):
    for shop in callable_shops(data):
        listed = section(instructions.for_shop(data, shop), "Product list")
        for product in data.products.values():
            line = re.search(rf"^- {product.sku}: .*$", listed, re.M).group()
            assert f"price ₹{product.price_inr}," in line
            assert f"stock {data.stock_for(shop, product.sku)}," in line


def test_internal_reasons_and_other_shops_are_left_out(data):
    names = {shop.name for shop in data.retailers.values()}
    for shop in callable_shops(data):
        brief = instructions.for_shop(data, shop).removeprefix(instructions.rules())
        assert "hint" not in brief and "fair share" not in brief
        assert data.retailers[shop].contact_id not in brief
        others = names - {data.retailers[shop].name}
        assert not [name for name in others if f"Shop: {name}," in brief]


def test_a_new_launch_is_called_new(data, monkeypatch):
    monkeypatch.setattr(settings, "NEW_LAUNCHES", ("P020",))
    new = section(instructions.for_shop(data, "R003"), "New product")
    assert "P020" in new and "newly launched" in new


def test_do_not_call_shops_get_no_instructions(data):
    with pytest.raises(ValueError, match="asked not to be called"):
        instructions.for_shop(data, "R001")


def test_command_line(capsys):
    assert instructions.main(["R003"]) == 0
    assert "Friends Provisions" in capsys.readouterr().out
    assert instructions.main(["R001"]) == 1
    assert instructions.main(["R999"]) == 1
    assert instructions.main([]) == 2
