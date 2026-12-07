"""Tek alıntıda aynı planın aylık ve yıllık fiyatı (Disney+ #20, #21, 2026-12-07).

Disney+ sayfası "Disney+ Reklamlı (249,90 TL/ay veya 2.499,00 TL/yıl)" yazıyor; model
aylık ve yıllık kaydı aynı alıntıyla doğru okudu ama "aynı alıntı farklı fiyat" kuralı
ikisini de şüpheli saydı. Kural, her fiyatın hemen ardında KENDİ kaydının periyodu
yazılıysa ve periyotlar farklıysa uygulanmaz; diğer hâller şüpheli kalır.
"""

import fiyat_kontrol as fk
from helpers import answer, plan

URL = "https://www.disneyplus.com/tr-tr"
QUOTE = "Disney+ Reklamlı (249,90 TL/ay veya 2.499,00 TL/yıl)"
PAGE = "\n".join(
    [
        "Planınızı seçin",
        QUOTE,
        "Disney+ Reklamsız (449,90 TL/ay veya 4.499,00 TL/yıl)",
        "İstediğiniz zaman iptal edin.",
    ]
)
SAME = "Aynı kanıt alıntısı"


def disney_targets():
    cat = {
        "servisler": [
            {
                "id": "disney-plus",
                "ad": "Disney+",
                "kategori": "video",
                "planlar": [
                    plan("reklamli", "Reklamlı (aylık)", 1, 249.9, URL),
                    plan("reklamsiz", "Reklamsız (aylık)", 2, 449.9, URL),
                    plan("reklamli-yillik", "Reklamlı (yıllık)", 1, 2499, URL, periyot="yillik"),
                    plan("reklamsiz-yillik", "Reklamsız (yıllık)", 2, 4499, URL, periyot="yillik"),
                ],
            }
        ],
        "operator_paketleri": [],
    }
    return fk.collect_targets(cat)


def run(page=PAGE, **override):
    data = {
        "reklamli": answer("disney-plus/reklamli", 249.9, QUOTE, False, 1.0),
        "reklamsiz": answer(
            "disney-plus/reklamsiz", 449.9, "Disney+ Reklamsız (449,90 TL/ay veya 4.499,00 TL/yıl)", False, 1.0
        ),
        "reklamli-yillik": answer("disney-plus/reklamli-yillik", 2499, QUOTE, False, 1.0, "yillik"),
        "reklamsiz-yillik": answer(
            "disney-plus/reklamsiz-yillik",
            4499,
            "Disney+ Reklamsız (449,90 TL/ay veya 4.499,00 TL/yıl)",
            False,
            1.0,
            "yillik",
        ),
    }
    data.update(override)
    findings = fk.validate_answers(disney_targets(), {a["plan_id"]: a for a in data.values()}, page)
    return {f.target.key: f for f in findings}


def same_quote_flagged(f):
    return any(SAME in r for r in f.reasons)


def test_monthly_and_yearly_of_one_plan_in_one_quote_is_ok():
    f = run()
    for key in ("disney-plus/reklamli", "disney-plus/reklamli-yillik"):
        assert not same_quote_flagged(f[key]), f[key].reasons
        assert fk.decide(f[key]) == "ok", (key, f[key].reasons)


def test_both_prices_raised_in_one_quote_is_not_flagged_as_same_quote():
    new_quote = "Disney+ Reklamlı (299,90 TL/ay veya 2.999,00 TL/yıl)"
    page = PAGE.replace(QUOTE, new_quote)
    f = run(
        page,
        **{
            "reklamli": answer("disney-plus/reklamli", 299.9, new_quote, True, 1.0),
            "reklamli-yillik": answer("disney-plus/reklamli-yillik", 2999, new_quote, True, 1.0, "yillik"),
        },
    )
    for key in ("disney-plus/reklamli", "disney-plus/reklamli-yillik"):
        assert f[key].changed and not same_quote_flagged(f[key]), f[key].reasons
        # Ad bağlama, değişen fiyatta sıkı kalır: aynı adlı iki kayıt → PR değil, elle kontrol.
        assert fk.decide(f[key]) == "issue"


def test_distinct_plans_with_distinct_periods_in_one_quote_may_become_pr():
    # Denetçi bulgusu: farklı adlı, farklı periyotlu iki plan tek cümlede ve ikisi de zamlı.
    # Veri doğru olduğundan PR'a gidebilir; fiyatlar yer değiştirirse gitmez.
    url = "https://example.com/plans"
    cat = {
        "servisler": [
            {
                "id": "ornek",
                "ad": "Örnek",
                "kategori": "video",
                "planlar": [
                    plan("standart", "Standart", 1, 199.9, url),
                    plan("premium", "Premium", 2, 1999, url, periyot="yillik"),
                ],
            }
        ],
        "operator_paketleri": [],
    }
    quote = "Standart 249,90 TL/ay. Premium 2.499 TL/yıl"
    targets = fk.collect_targets(cat)

    def decide(std, prem):
        ans = [
            answer("ornek/standart", std, quote, True, 1.0),
            answer("ornek/premium", prem, quote, True, 1.0, "yillik"),
        ]
        by_id = {a["plan_id"]: a for a in ans}
        return {f.target.key: fk.decide(f) for f in fk.validate_answers(targets, by_id, quote)}

    assert set(decide(249.9, 2499).values()) == {"pr"}
    assert "pr" not in decide(2499, 249.9).values()


def test_own_period_is_none_when_ambiguous():
    assert fk.own_period(249.9, "249,90 TL (aylık)") is None
    assert fk.own_period(749.9, "3 aylık 749,90 TL") is None
    assert fk.own_period(249.9, "Reklamlı 249,90 TL ve 2.499,00 TL") is None
    assert fk.own_period(2499, "10 ay öde, 12 ay izle: 2.499 TL/yıl") == "yillik"


def test_two_monthly_plans_in_one_quote_stay_suspicious():
    quote = "Reklamlı 249,90 TL/ay, Reklamsız 449,90 TL/ay"
    page = PAGE + "\n" + quote
    f = run(
        page,
        **{
            "reklamli": answer("disney-plus/reklamli", 249.9, quote, False, 1.0),
            "reklamsiz": answer("disney-plus/reklamsiz", 449.9, quote, False, 1.0),
        },
    )
    assert same_quote_flagged(f["disney-plus/reklamli"])
    assert same_quote_flagged(f["disney-plus/reklamsiz"])


def test_price_tagged_with_another_period_stays_suspicious():
    # Model yıllık fiyatı aylık kayda yazdı: 2.499'un ardında "/yıl" var, kayıt aylık.
    f = run(
        **{
            "reklamli": answer("disney-plus/reklamli", 2499, QUOTE, True, 1.0),
        }
    )
    # Fiyatlar burada aynı (2.499) olduğundan "aynı alıntı" kuralı değil ad bağlama yakalar.
    assert f["disney-plus/reklamli"].reasons
    assert fk.decide(f["disney-plus/reklamli"]) == "issue"
    assert fk.own_period(2499, QUOTE) == "yillik"
    assert fk.own_period(249.9, QUOTE) == "aylik"


def test_price_without_its_own_period_stays_suspicious():
    quote = "Disney+ Reklamlı 249,90 TL ve 2.499,00 TL, yıllık ödemede avantaj"
    page = PAGE + "\n" + quote
    f = run(
        page,
        **{
            "reklamli": answer("disney-plus/reklamli", 249.9, quote, False, 1.0),
            "reklamli-yillik": answer("disney-plus/reklamli-yillik", 2499, quote, False, 1.0, "yillik"),
        },
    )
    assert same_quote_flagged(f["disney-plus/reklamli"])
    assert same_quote_flagged(f["disney-plus/reklamli-yillik"])
