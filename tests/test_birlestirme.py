"""F2.39: botun fiyat PR'ını kendi kendine birleştirme kuralları (KR-056 e, KR-064).

Birleştirme yalnız şu koşullarda: her değişen kayıt için iki okuma farklı günlerde aynı fiyatı
verir, her okumada kodun kontrolleri gerekçesiz geçer, kanıt alıntısında fiyat ve plan adı geçer,
değişiklik düşüş değildir ve %60'ı (UNUSUAL_INCREASE_PCT) aşmaz, şema geçer, PR dalında botun
yazmadığı değişiklik yoktur. Aksi hâlde PR açık kalır ("bekle" ya da "elle kontrol" issue'su).
"""

import copy
import json

import fiyat_kontrol as fk
import pytest
from helpers import (
    SPOTIFY_URL,
    FakeGemini,
    FakeGit,
    FakeGitHub,
    answer,
    catalog,
    default_answers,
    make_root,
    pages,
    run,
)

SCHEMA = json.loads((fk.ROOT / "sema" / "fiyatlar.schema.json").read_text(encoding="utf-8"))
NAMED_QUOTE = "Bireysel İlk 1 ay boyunca ücretsiz, sonra ayda ₺129"
# Karar adları (koddaki sabitlerle aynı olduğu test_decision_names'de denetlenir).
MERGE, WAIT, HOLD = "birlestir", "bekle", "elle-kontrol"
GOOD_PR = {
    "files": [{"path": "fiyatlar.json"}],
    "mergeable": "MERGEABLE",
    "isDraft": False,
    "baseRefName": "main",
    "isCrossRepository": False,
    "author": {"login": "app/github-actions"},
}
OWNER = "Camular"


def targets(cat=None):
    return {t.key: t for t in fk.collect_targets(cat or catalog())}


def finding(key, price, quote=NAMED_QUOTE, reasons=(), cat=None, model="gemini-test"):
    t = targets(cat)[key]
    return fk.Finding(t, float(price), abs(price - t.price) >= 0.005, quote, 0.95, list(reasons), t.url or "", model)


def branch_of(base, *changes, day="2026-11-16"):
    """Botun apply_changes ile yazacağı PR dalı kataloğu."""
    branch, _ = fk.apply_changes(base, None, [finding(k, p, cat=base) for k, p in changes], day)
    return branch


def reading(key, price, date, clean=True, plan=True, model="gemini-test", mode=fk.MODE_ACTIONS):
    return fk.Reading(key, float(price), date, clean, plan, model, mode)


def decide(base, branch, readings, pr=None):
    return fk.decide_merge(base, branch, SCHEMA, readings, pr or GOOD_PR, "main", owner=OWNER)


# --------------------------------------------------------------------------
# Okuma kaydı: alıntıda plan adı, işaret biçimi, ayrıştırma
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "quote,expected",
    [
        (NAMED_QUOTE, True),  # plan adı + fiyat ₺ ile
        ("sonra ayda ₺129", False),  # F2.42 Spotify alıntısı: plan adı yok
        ("Bireysel plan aylık", False),  # plan adı var, fiyat yok
        ("Bireysel aylık 129", False),  # fiyat ₺/TL olmadan geçiyor
        ("Aile sonra ayda ₺129", False),  # başka planın adı
    ],
)
def test_quote_names_plan(quote, expected):
    assert fk.quote_names_plan(targets()["spotify/bireysel"], 129.0, quote) is expected


def test_quote_names_plan_generic_plan_name_needs_service_name():
    # Plan adı yalnız genel sözcükse ("Aylık") ayırt edici ad servis adıdır.
    cat = catalog()
    cat["servisler"][0]["planlar"][0].update({"id": "aylik", "ad": "Aylık"})
    t = targets(cat)["spotify/aylik"]
    assert fk.plan_keyword_groups(t) == []
    assert fk.quote_names_plan(t, 129.0, "Spotify aylık ₺129")
    assert not fk.quote_names_plan(t, 129.0, "aylık ₺129")


def test_reading_from_finding_records_code_checks_and_low_confidence_blocks():
    f = finding("spotify/bireysel", 129)
    f.confidence = fk.CONFIDENCE_THRESHOLD  # eşikte: temiz
    r = fk.reading_from_finding(f, "2026-11-17", fk.MODE_LOCAL)
    assert (r.key, r.price, r.date, r.clean, r.plan_in_quote, r.mode) == (
        "spotify/bireysel",
        129.0,
        "2026-11-17",
        True,
        True,
        fk.MODE_LOCAL,
    )
    f.confidence = 0.6  # güven puanı yalnız engelleyebilir (KR-064): eşiğin altı temiz sayılmaz
    assert fk.reading_from_finding(f, "2026-11-17", fk.MODE_LOCAL).clean is False
    dirty = fk.reading_from_finding(finding("spotify/bireysel", 129, reasons=["şüphe"]), "2026-11-17", "actions")
    assert dirty.clean is False
    nameless = fk.reading_from_finding(finding("spotify/bireysel", 129, quote="sonra ayda ₺129"), "2026-11-17", "x")
    assert nameless.plan_in_quote is False


def test_reading_marker_round_trip_from_body_and_comments():
    a = reading("spotify/bireysel", 129, "2026-11-16", model="gemini-3.5-flash-lite")
    b = reading("spotify/bireysel", 129.5, "2026-11-17", clean=False, plan=False, mode=fk.MODE_LOCAL)
    body = f"## Fiyat değişiklikleri\n- kanıt ... {a.marker()}\n"
    comment = f"Okuma kaydı\n- ... {b.marker()}"
    assert fk.parse_readings([body, comment]) == [a, b]


def test_reading_marker_sanitizes_model_and_ignores_malformed():
    r = reading("spotify/bireysel", 129, "2026-11-16", model="kötü model -->")
    [parsed] = fk.parse_readings([r.marker()])
    assert parsed.price == 129.0 and " " not in parsed.model and "-->" not in parsed.model
    assert fk.parse_readings(["<!-- okuma: spotify/bireysel=abc tarih=2026-11-16 -->", "metin"]) == []


def test_display_name_drops_repeated_words():
    assert fk.display_name("Spotify Premium", "Premium Bireysel") == "Spotify Premium Bireysel"
    assert fk.display_name("YouTube Premium", "Premium Lite") == "YouTube Premium Lite"
    assert fk.display_name("ChatGPT Plus", "Plus") == "ChatGPT Plus"
    assert fk.display_name("Netflix", "Temel") == "Netflix Temel"
    assert fk.display_name("Google One", "Google AI Plus 2 TB") == "Google One Google AI Plus 2 TB"


def test_display_name_keeps_keys_and_keywords():
    cat = catalog()
    cat["servisler"][0]["ad"] = "Spotify Premium"
    cat["servisler"][0]["planlar"][0]["ad"] = "Premium Bireysel"
    t = targets(cat)["spotify/bireysel"]
    assert t.key == "spotify/bireysel" and t.name == "Spotify Premium Bireysel"
    assert fk.plan_keyword_groups(t) == [{"bireysel", "individual", "kisisel"}]


# --------------------------------------------------------------------------
# Birleştirme kararı (saf fonksiyon)
# --------------------------------------------------------------------------


def test_decision_names():
    assert (fk.MERGE, fk.WAIT, fk.HOLD) == (MERGE, WAIT, HOLD)


def test_two_clean_readings_on_two_days_merge():
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    d = decide(base, branch, [reading("spotify/bireysel", 129, "2026-11-16"), reading("spotify/bireysel", 129, "2026-11-17")])
    assert d.action == MERGE, d.reasons
    assert [(c.key, c.old, c.new) for c in d.changes] == [("spotify/bireysel", 115.0, 129.0)]


@pytest.mark.parametrize(
    "dates",
    [
        ["2026-11-16"],  # tek okuma
        ["2026-11-16", "2026-11-16"],  # aynı gün iki okuma (Actions + yerel)
        ["2026-11-16", "2026-11-16", "2026-11-16"],
        [],  # okuma kaydı hiç yok (F2.39 öncesi PR)
    ],
)
def test_second_day_missing_waits(dates):
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    d = decide(base, branch, [reading("spotify/bireysel", 129, day) for day in dates])
    assert d.action == WAIT
    assert any("farklı gün" in r for r in d.reasons)


@pytest.mark.parametrize(
    "price,clean,plan,why",
    [
        (135, True, True, "farklı fiyat"),
        (115, True, True, "farklı fiyat"),  # sayfa eski fiyata döndü
        (129, False, True, "gerekçe"),
        (129, True, False, "plan adı"),
    ],
)
def test_bad_reading_holds(price, clean, plan, why):
    bad = reading("spotify/bireysel", price, "2026-11-17", clean=clean, plan=plan)
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    readings = [reading("spotify/bireysel", 129, "2026-11-15"), reading("spotify/bireysel", 129, "2026-11-16"), bad]
    d = decide(base, branch, readings)
    assert d.action == HOLD
    assert any(why in r and "spotify/bireysel" in r for r in d.reasons), d.reasons


def _two_days(key, price):
    return [reading(key, price, "2026-11-16"), reading(key, price, "2026-11-17")]


@pytest.mark.parametrize(
    "old,new,action",
    [
        (100, 160, MERGE),  # tam %60: sınırda, aşmıyor
        (99, 158.4, MERGE),  # tam %60 (kayan nokta 60.00000000000001 vermesin)
        (100, 160.01, HOLD),  # %60,01
        (49.99, 79.99, HOLD),  # YouTube Lite bilinen zammı %60,01 (KR-064)
        (100, 250, HOLD),
        (129, 115, HOLD),  # düşüş her zaman elle
        (100, 99.99, HOLD),
    ],
)
def test_change_size_limit_uses_bot_constant(old, new, action):
    base = catalog()
    base["servisler"][0]["planlar"][0]["fiyat_tl"] = old
    branch = branch_of(base, ("spotify/bireysel", new))
    d = decide(base, branch, _two_days("spotify/bireysel", new))
    assert d.action == action, d.reasons
    if action == HOLD:
        assert any(f"%{fk.UNUSUAL_INCREASE_PCT:g}" in r or "düşüş" in r for r in d.reasons)


def test_schema_failure_holds():
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    branch["servisler"][0]["planlar"][0]["kontrol_tarihi"] = "dün"
    d = decide(base, branch, _two_days("spotify/bireysel", 129))
    assert d.action == HOLD and any("şema" in r.lower() for r in d.reasons)


@pytest.mark.parametrize(
    "tamper,why",
    [
        (lambda b, m: b["servisler"][0]["planlar"][1].__setitem__("ad", "Aile Plus"), "botun yazmadığı"),
        (lambda b, m: b["servisler"][2]["planlar"][0].__setitem__("fiyat_tl", 239.9), "izleme"),  # izlenmeyen kayıt
        (lambda b, m: m.__setitem__("surum", 2), "sürüm"),  # main bu arada ilerledi
        (lambda b, m: m["servisler"][0]["planlar"][0].__setitem__("fiyat_tl", 119), "önceki fiyat"),
    ],
)
def test_unexpected_difference_between_branch_and_base_holds(tamper, why):
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    base2 = copy.deepcopy(base)
    tamper(branch, base2)
    d = decide(base2, branch, _two_days("spotify/bireysel", 129))
    assert d.action == HOLD
    assert any(why in r for r in d.reasons), d.reasons


def test_unverified_base_entry_is_never_self_merged():
    # Tahmini kayıt (exxen/reklamli, dogrulandi: false) bot tarafından PR'a hiç yazılmaz; dalda görünürse elle.
    base = catalog()
    base["servisler"][1]["planlar"][0]["izleme_url"] = "https://www.exxen.com/tr/paketler"
    branch = branch_of(base, ("exxen/reklamli", 299.9))
    d = decide(base, branch, _two_days("exxen/reklamli", 299.9))
    assert d.action == HOLD and any("tahmini" in r for r in d.reasons)


def test_trusted_texts_keep_body_bot_and_owner_comments_only():
    details = {
        "body": "gövde",
        "comments": [
            {"body": "bot", "author": {"login": "github-actions"}, "authorAssociation": "NONE"},
            {"body": "sahip", "author": {"login": "Camular"}, "authorAssociation": "OWNER"},
            {"body": "yabancı", "author": {"login": "kotu"}, "authorAssociation": "NONE"},
            {"body": "katkı", "author": {"login": "x"}, "authorAssociation": "CONTRIBUTOR"},
        ],
    }
    bot_pr = {**details, "isCrossRepository": False, "author": {"login": "app/github-actions"}}
    assert fk.trusted_texts(bot_pr, OWNER) == ["gövde", "bot", "sahip"]
    owner_pr = {**details, "isCrossRepository": False, "author": {"login": OWNER}}  # yerel koşunun PR'ı
    assert fk.trusted_texts(owner_pr, OWNER) == ["gövde", "bot", "sahip"]


@pytest.mark.parametrize(
    "pr",
    [
        {"isCrossRepository": True, "author": {"login": "app/github-actions"}},  # çatal (fork)
        {"isCrossRepository": False, "author": {"login": "kotu"}},  # aynı depo dalından yabancı PR
        {"author": {"login": "app/github-actions"}},  # alan yoksa güvenilmez
        {"isCrossRepository": False},
        {"isCrossRepository": False, "author": {"login": OWNER}, "headRepositoryOwner": {"login": "kotu"}},
    ],
)
def test_foreign_pr_body_is_not_trusted_and_never_merges(pr):
    details = {"body": "gövde", "comments": [], **pr}
    assert fk.trusted_texts(details, OWNER) == []
    assert not fk.is_bot_pr(details, OWNER)
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    plain = {k: v for k, v in GOOD_PR.items() if k not in ("author", "isCrossRepository")}
    d = decide(base, branch, _two_days("spotify/bireysel", 129), {**plain, **pr})
    assert d.action == HOLD and any("bot" in r and "PR" in r for r in d.reasons), d.reasons


def test_is_bot_pr_accepts_bot_and_owner_only():
    assert fk.is_bot_pr({"isCrossRepository": False, "author": {"login": "app/github-actions"}}, "")
    assert fk.is_bot_pr({"isCrossRepository": False, "author": {"login": OWNER}}, OWNER)
    assert not fk.is_bot_pr({"isCrossRepository": False, "author": {"login": OWNER}}, "")  # sahip bilinmiyorsa
    assert fk.pick_bot_pr(
        [
            {"number": 7, "headRefName": fk.BRANCH, "isCrossRepository": True, "author": {"login": "kotu"}},
            {"number": 8, "headRefName": fk.BRANCH, "isCrossRepository": False, "author": {"login": "kotu"}},
            {"number": 9, "headRefName": "baska", "isCrossRepository": False, "author": {"login": OWNER}},
            {"number": 51, "headRefName": fk.BRANCH, "isCrossRepository": False, "author": {"login": OWNER}},
        ],
        fk.BRANCH,
        OWNER,
    )["number"] == 51


def test_multi_key_pr_is_all_or_nothing():
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129), ("spotify/aile", 219))
    ok = _two_days("spotify/bireysel", 129)
    d = decide(base, branch, ok + [reading("spotify/aile", 219, "2026-11-16"), reading("spotify/aile", 219, "2026-11-17", plan=False)])
    assert d.action == HOLD
    assert all("spotify/aile" in r for r in d.reasons), d.reasons  # yalnız sorunlu kayıt yazılır
    waiting = decide(base, branch, ok + [reading("spotify/aile", 219, "2026-11-16")])
    assert waiting.action == WAIT
    both = decide(base, branch, ok + _two_days("spotify/aile", 219))
    assert both.action == MERGE and {c.key for c in both.changes} == {"spotify/bireysel", "spotify/aile"}


def test_hold_beats_wait():
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129), ("spotify/aile", 150))  # aile düşüş
    d = decide(base, branch, [reading("spotify/bireysel", 129, "2026-11-16")] + _two_days("spotify/aile", 150))
    assert d.action == HOLD


@pytest.mark.parametrize(
    "override,action",
    [
        ({"files": [{"path": "fiyatlar.json"}, {"path": "scripts/fiyat_kontrol.py"}]}, HOLD),
        ({"mergeable": "CONFLICTING"}, WAIT),  # geçici: elle kontrol kaydı açılmaz, okumalar sürer
        ({"isDraft": True}, WAIT),  # taslak = insan "dur" dedi; taslaktan çıkınca koşullar yeniden bakılır
        ({"baseRefName": "baska-dal"}, HOLD),
        ({"mergeable": "UNKNOWN"}, WAIT),  # GitHub henüz hesaplamadı
    ],
)
def test_pr_level_conditions(override, action):
    base = catalog()
    branch = branch_of(base, ("spotify/bireysel", 129))
    d = decide(base, branch, _two_days("spotify/bireysel", 129), {**GOOD_PR, **override})
    assert d.action == action, d.reasons


def test_pr_without_price_change_holds():
    base = catalog()
    branch = copy.deepcopy(base)
    branch["surum"] = 2
    assert decide(base, branch, []).action == HOLD


# --------------------------------------------------------------------------
# Akış: sahte GitHub/git ile koşular
# --------------------------------------------------------------------------


def hike(quote=NAMED_QUOTE, price=129):
    return default_answers(
        **{
            SPOTIFY_URL: [
                answer("spotify/bireysel", price, quote, True),
                answer("spotify/aile", 199, "Sonra ayda ₺199", False),
            ]
        }
    )


def day_run(root, gh, git, day, quote=NAMED_QUOTE, price=129, **kw):
    return run(root, day=day, gemini=FakeGemini(hike(quote, price)), page_map=pages(b=str(price)), gh=gh, git=git, **kw)


def hold_titles(gh):
    return [t for t, _ in gh.created_issues if t.startswith("Elle kontrol: fiyat PR'ı")]


def test_two_day_flow_merges_and_records(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    s1, _, _ = day_run(root, gh, git, "2026-11-16")
    [pr] = gh.prs
    assert "<!-- okuma: spotify/bireysel=129.00 tarih=2026-11-16 temiz=1 plan=1" in pr["body"]
    assert gh.merged == [] and hold_titles(gh) == []
    assert "bekliyor" in s1["birlestirme"]

    s2, _, _ = day_run(root, gh, git, "2026-11-17")
    [merge] = gh.merged
    assert merge["number"] == pr["number"] and merge["sha"] == git.sha and merge["branch"] == fk.BRANCH
    comments = gh.comments[pr["number"]]
    assert any("tarih=2026-11-17" in c for c in comments)  # ikinci okuma PR'a yazıldı
    assert any("birleştir" in c.lower() and "2026-11-16" in c and "2026-11-17" in c for c in comments)
    assert "birleştirildi" in s2["birlestirme"] and s2["basarisiz_islemler"] == []
    log = json.loads((root / "durum" / "birlestirmeler.json").read_text(encoding="utf-8"))
    [entry] = log["kayitlar"]
    assert entry["karar"] == "birlesti" and entry["pr"] == pr["number"] and entry["tarih"] == "2026-11-17"
    [k] = entry["degisiklikler"]
    assert (k["kayit"], k["eski"], k["yeni"]) == ("spotify/bireysel", 115, 129)
    assert [o["tarih"] for o in k["okumalar"]] == ["2026-11-16", "2026-11-17"]
    assert "durum/birlestirmeler.json" in git.main_commits[-1]


def test_same_day_second_run_does_not_merge(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    day_run(root, gh, git, "2026-11-16", mode=fk.MODE_LOCAL, local_urls=(SPOTIFY_URL,))
    assert gh.merged == [] and hold_titles(gh) == []


def test_plan_name_missing_holds_with_one_issue_and_one_record(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16", quote="sonra ayda ₺129")
    day_run(root, gh, git, "2026-11-17", quote="sonra ayda ₺129")
    day_run(root, gh, git, "2026-11-18", quote="sonra ayda ₺129")
    assert gh.merged == []
    [title] = hold_titles(gh)
    assert title == f"Elle kontrol: fiyat PR'ı #{gh.prs[0]['number']} kendiliğinden birleşmedi"
    body = next(b for t, b in gh.created_issues if t == title)
    assert "spotify/bireysel" in body and "plan adı" in body
    log = json.loads((root / "durum" / "birlestirmeler.json").read_text(encoding="utf-8"))
    assert [e["karar"] for e in log["kayitlar"]] == ["elle-kontrol"]


def test_unusual_change_held_from_day_one(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16", quote="Bireysel İlk 1 ay boyunca ücretsiz, sonra ayda ₺189", price=189)
    assert gh.merged == [] and len(hold_titles(gh)) == 1  # +%64: ilk gün elle kontrol


def test_dry_run_never_merges(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    s, _, _ = day_run(root, gh, git, "2026-11-17", dry_run=True)
    assert gh.merged == []
    assert "dry-run" in s["birlestirme"]


def test_forged_reading_comment_is_ignored(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    number = gh.prs[0]["number"]
    forged = fk.Reading("spotify/bireysel", 129.0, "2026-11-15", True, True, "x", fk.MODE_ACTIONS)
    gh.foreign_comments[number] = [{"body": forged.marker(), "author": {"login": "yabanci"}, "authorAssociation": "NONE"}]
    day_run(root, gh, git, "2026-11-16", mode=fk.MODE_LOCAL, local_urls=(SPOTIFY_URL,))
    assert gh.merged == []


def test_local_mode_merges_and_uses_own_record_file(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    local = {"mode": fk.MODE_LOCAL, "local_urls": (SPOTIFY_URL,)}
    day_run(root, gh, git, "2026-11-16", **local)
    day_run(root, gh, git, "2026-11-17", **local)
    assert len(gh.merged) == 1
    assert (root / "durum" / fk.MERGE_LOG_FILES[fk.MODE_LOCAL]).exists()
    assert not (root / "durum" / fk.MERGE_LOG_FILES[fk.MODE_ACTIONS]).exists()


def test_merge_race_lost_to_other_run_is_not_a_failure(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")

    def other_run_merged(g):
        g.prs = []
        raise RuntimeError("HTTP 405: Pull Request is not mergeable")

    gh.on_merge = other_run_merged
    s, _, _ = day_run(root, gh, git, "2026-11-17")
    assert s["basarisiz_islemler"] == []


def test_merge_failure_with_pr_still_open_is_reported(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(fail_on={"merge_pr"}), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    s, _, _ = day_run(root, gh, git, "2026-11-17")
    assert gh.merged == [] and s["basarisiz_islemler"]
    assert not (root / "durum" / "birlestirmeler.json").exists()


def test_mergeable_unknown_is_asked_again_before_deciding(tmp_path):
    class SlowGitHub(FakeGitHub):
        asks = 0

        def pr_details(self, number):
            data = super().pr_details(number)
            self.asks += 1
            if self.asks % 2 == 1:  # her koşunun ilk sorgusu henüz hesaplanmamış
                data["mergeable"] = "UNKNOWN"
            return data

    root = make_root(tmp_path)
    gh, git = SlowGitHub(), FakeGit()
    waits = []
    day_run(root, gh, git, "2026-11-16", sleep=waits.append)
    day_run(root, gh, git, "2026-11-17", sleep=waits.append)
    assert len(gh.merged) == 1 and waits == [fk.MERGEABLE_WAIT, fk.MERGEABLE_WAIT]


def test_held_pr_gets_no_daily_reading_comments(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16", quote="sonra ayda ₺129")
    day_run(root, gh, git, "2026-11-17", quote="sonra ayda ₺129")
    assert gh.comments.get(gh.prs[0]["number"], []) == []


def test_branch_moved_since_read_waits(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    gh.details[gh.prs[0]["number"]] = {"headRefOid": "baska-uc"}
    day_run(root, gh, git, "2026-11-17")
    assert gh.merged == []


def test_pr_body_and_reminder_describe_self_merge(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    body = gh.created_prs[0]["body"]
    assert "kendisi birleştirir" in body and "Birleştirmeden önce" not in body
    assert gh.created_prs[0]["base"] == "main"
    gh.prs[0]["createdAt"] = "2026-11-10T06:00:00Z"
    import datetime as dt

    day_run(root, gh, git, "2026-11-16", now=dt.datetime(2026, 11, 16, 9, tzinfo=dt.timezone.utc))
    reminder = next(b for t, b in gh.created_issues if t.startswith("Hatırlatma: fiyat PR'ı"))
    assert "kendiliğinden birleşmedi" in reminder or "kendisi birleştirir" in reminder
    assert "kontrol edip birleştir ya da kapat" not in reminder


def test_hold_issue_closed_when_pr_no_longer_open(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16", quote="sonra ayda ₺129")
    [title] = hold_titles(gh)
    gh.prs = []  # insan PR'ı kapattı
    run(root, day="2026-11-17", gemini=FakeGemini(default_answers()), gh=gh, git=FakeGit())
    assert title in [t for t, _ in gh.created_issues] and not any(i["title"] == title for i in gh.issues)


def test_custom_base_branch_for_rehearsal(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    git.other_branches["deneme/taban"] = {"fiyatlar.json": fk.dump_json(catalog())}
    kw = {"branch": "deneme/bot", "base_branch": "deneme/taban"}
    day_run(root, gh, git, "2026-11-16", **kw)
    assert gh.created_prs[0]["base"] == "deneme/taban" and git.published[0]["base"] == "deneme/taban"
    day_run(root, gh, git, "2026-11-17", **kw)
    assert [m["branch"] for m in gh.merged] == ["deneme/bot"]


def test_pr_against_other_base_is_never_merged(tmp_path):
    # Prova tabanıyla çalışan koşu main'e açılmış PR'ı birleştiremez (ve tersi).
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    gh.details[gh.prs[0]["number"]] = {"baseRefName": "deneme/taban"}
    day_run(root, gh, git, "2026-11-17")
    assert gh.merged == [] and len(hold_titles(gh)) == 1


# --------------------------------------------------------------------------
# Haftalık tek özet
# --------------------------------------------------------------------------


def write_log(root, mode, entries):
    path = root / "durum" / fk.MERGE_LOG_FILES[mode]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(fk.dump_json({"kayitlar": entries}), encoding="utf-8")


def merged_entry(day, pr, mode=fk.MODE_ACTIONS, karar="birlesti"):
    return {
        "tarih": day,
        "pr": pr,
        "karar": karar,
        "mod": mode,
        "degisiklikler": [
            {
                "kayit": "spotify/bireysel",
                "ad": "Spotify Bireysel",
                "eski": 115,
                "yeni": 129,
                "okumalar": [{"tarih": "2026-11-26", "model": "m", "mod": mode}],
            }
        ],
        "nedenler": [] if karar == "birlesti" else ["spotify/bireysel: kanıt alıntısında plan adı yok"],
    }


def test_weekly_summary_once_per_week_and_previous_closed(tmp_path):
    root = make_root(tmp_path)
    write_log(root, fk.MODE_ACTIONS, [merged_entry("2026-11-20", 3), merged_entry("2026-11-27", 21)])
    write_log(root, fk.MODE_LOCAL, [merged_entry("2026-11-28", 22, fk.MODE_LOCAL, "elle-kontrol")])
    old = {"number": 7, "title": "Haftalık fiyat özeti 2026-H48", "body": "x", "labels": [{"name": fk.ISSUE_LABEL}]}
    gh = FakeGitHub(issues=[old])
    run(root, day="2026-11-30", gemini=FakeGemini(default_answers()), gh=gh, weekly=True)
    weekly = [(t, b) for t, b in gh.created_issues if t.startswith("Haftalık fiyat özeti")]
    assert [t for t, _ in weekly] == ["Haftalık fiyat özeti 2026-H49"]
    body = weekly[0][1]
    assert "#21" in body and "#22" in body and "#3" not in body  # yalnız son 7 gün
    assert "115 TL → 129 TL" in body and "plan adı" in body
    assert [n for n, _ in gh.closed_issues] == [7]
    run(root, day="2026-11-30", gemini=FakeGemini(default_answers()), gh=gh, weekly=True)
    assert len([t for t, _ in gh.created_issues if t.startswith("Haftalık fiyat özeti")]) == 1


def test_weekly_summary_without_merges(tmp_path):
    root = make_root(tmp_path)
    gh = FakeGitHub()
    run(root, day="2026-11-30", gemini=FakeGemini(default_answers()), gh=gh, weekly=True)
    [(title, body)] = [(t, b) for t, b in gh.created_issues if t.startswith("Haftalık fiyat özeti")]
    assert "bu hafta birleştirme yok" in body.lower()


def test_weekly_summary_not_in_daily_or_local_runs(tmp_path):
    root = make_root(tmp_path)
    gh = FakeGitHub()
    run(root, day="2026-12-01", gemini=FakeGemini(default_answers()), gh=gh)
    run(root, day="2026-11-30", gemini=FakeGemini(default_answers()), gh=gh, mode=fk.MODE_LOCAL, local_urls=(SPOTIFY_URL,))
    assert not any(t.startswith("Haftalık fiyat özeti") for t, _ in gh.created_issues)


def test_merge_log_is_bounded(tmp_path):
    root = make_root(tmp_path)
    write_log(root, fk.MODE_ACTIONS, [merged_entry("2026-01-01", i) for i in range(fk.MERGE_LOG_LIMIT)])
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    day_run(root, gh, git, "2026-11-17")
    log = json.loads((root / "durum" / "birlestirmeler.json").read_text(encoding="utf-8"))
    assert len(log["kayitlar"]) == fk.MERGE_LOG_LIMIT and log["kayitlar"][-1]["tarih"] == "2026-11-17"


# --------------------------------------------------------------------------
# Denetim turu 1 (F2.39): sahte PR, güven puanı, alıntıdaki işaret, merge_pr, okuma tarihi, geçici nedenler
# --------------------------------------------------------------------------

FORGED_BODY = "\n".join(
    fk.Reading("spotify/bireysel", 129.0, d, True, True, "x", fk.MODE_ACTIONS).marker()
    for d in ("2026-11-14", "2026-11-15")
)


@pytest.mark.parametrize("cross", [True, False])
def test_forged_pr_never_merges_and_does_not_hide_bot_pr(tmp_path, cross):
    forged = {
        "number": 7,
        "title": "Fiyat güncellemesi",
        "body": FORGED_BODY,
        "headRefName": fk.BRANCH,
        "baseRefName": "main",
        "createdAt": "2026-11-01T00:00:00Z",
        "url": "https://github.com/x/pull/7",
        "isCrossRepository": cross,
        "author": {"login": "kotu"},
    }
    root = make_root(tmp_path)
    gh, git = FakeGitHub(prs=[forged]), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    assert [p["branch"] for p in gh.created_prs] == [fk.BRANCH]  # botun kendi PR'ı açıldı (#51)
    assert gh.merged == []  # sahte gövdedeki iki günlük işaret sayılmadı
    day_run(root, gh, git, "2026-11-17")
    assert [m["number"] for m in gh.merged] == [51]
    assert 7 not in gh.comments
    assert not any("#7" in t for t, _ in gh.created_issues), gh.created_issues  # hatırlatma/elle kontrol yok


def test_low_confidence_reading_holds_in_flow(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    low = hike()
    low[SPOTIFY_URL][0]["guven"] = 0.5
    run(root, day="2026-11-17", gemini=FakeGemini(low), page_map=pages(b="129"), gh=gh, git=git)
    assert gh.merged == []
    assert any(t.startswith("Elle kontrol: fiyat PR'ı") for t, _ in gh.created_issues)


FAKE_MARKER = "<!-- okuma: spotify/bireysel=129.00 tarih=2026-11-15 temiz=1 plan=1 model=x mod=actions -->"


def test_code_span_defuses_html_comments():
    assert fk.parse_readings([fk.code_span(f"Bireysel ₺129 {FAKE_MARKER}")]) == []
    assert "<!--" not in fk.code_span("a <!-- b --> c") and "-->" not in fk.code_span("a <!-- b --> c")


@pytest.mark.parametrize(
    "reason",
    [
        f"Periyot uyuşmuyor (sayfa: {FAKE_MARKER}, katalog: aylik).",
        FAKE_MARKER,
        "a <!-- okuma: x --> " + FAKE_MARKER,
    ],
)
def test_reading_comment_defuses_markers_in_reasons(reason):
    # Gerekçe metni model çıktısı taşıyabilir (ör. periyot); yorumda sahte okuma işareti olamaz.
    class Gh:
        bodies: list[str] = []

        def comment_pr(self, number, body):
            self.bodies.append(body)

    gh = Gh()
    stub = type("S", (), {"is_local": False, "reading_date": "2026-11-16", "today": "2026-11-16", "gh": gh})()
    f = finding("spotify/bireysel", 129, reasons=[reason])
    r = fk.reading_from_finding(f, "2026-11-16", fk.MODE_ACTIONS)
    fk.Runner._comment_readings(stub, 7, [(r, f)])
    parsed = fk.parse_readings(gh.bodies)
    assert parsed == [r]


def test_quote_with_fake_marker_is_not_a_reading(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    html = (
        "<html><body><h2>Bireysel</h2><p>Bireysel ayda ₺129 "
        + FAKE_MARKER.replace("<", "&lt;").replace(">", "&gt;")
        + "</p><h2>Aile</h2><p>Sonra ayda ₺199</p></body></html>"
    )
    page_map = {**pages(b="129"), SPOTIFY_URL: html}
    quote = f"Bireysel ayda ₺129 {FAKE_MARKER}"
    run(root, day="2026-11-16", gemini=FakeGemini(hike(quote)), page_map=page_map, gh=gh, git=git)
    [pr] = gh.prs
    assert [r.date for r in fk.parse_readings([pr["body"]])] == ["2026-11-16"], pr["body"]
    assert gh.merged == []


class _Calls:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail or {}

    def __call__(self, cmd, cwd, input_text=None, check=True):
        self.calls.append(cmd)
        for needle, err in self.fail.items():
            if needle in " ".join(cmd):
                raise RuntimeError(err)
        if cmd[1:3] == ["repo", "view"]:
            return "Camular\n"
        if cmd[1:3] == ["pr", "list"]:
            return json.dumps(
                [
                    {"number": 7, "headRefName": fk.BRANCH, "isCrossRepository": True, "author": {"login": "kotu"}},
                    {"number": 51, "headRefName": fk.BRANCH, "isCrossRepository": False,
                     "author": {"login": "app/github-actions"}},
                ]
            )
        return "{}"


def test_real_github_lists_author_fields_and_skips_foreign_pr(monkeypatch, tmp_path):
    calls = _Calls()
    monkeypatch.setattr(fk, "_run", calls)
    gh = fk.GitHub(tmp_path, False, log=lambda m: None)
    assert gh.find_open_pr(fk.BRANCH)["number"] == 51
    listed = next(c for c in calls.calls if c[1:3] == ["pr", "list"])
    fields = listed[listed.index("--json") + 1].split(",")
    assert {"isCrossRepository", "author", "headRefName"} <= set(fields)
    gh.pr_details(51)
    viewed = next(c for c in calls.calls if c[1:3] == ["pr", "view"])
    assert {"isCrossRepository", "author", "headRefOid"} <= set(viewed[viewed.index("--json") + 1].split(","))
    assert gh.repo_owner() == "Camular" and sum(c[1:3] == ["repo", "view"] for c in calls.calls) == 1


def test_real_merge_pr_arguments(monkeypatch, tmp_path):
    calls = _Calls()
    monkeypatch.setattr(fk, "_run", calls)
    fk.GitHub(tmp_path, False, log=lambda m: None).merge_pr(16, "abc123", "Başlık", "fiyat/guncelleme")
    assert calls.calls == [
        ["gh", "api", "--method", "PUT", "repos/{owner}/{repo}/pulls/16/merge", "-f", "merge_method=squash",
         "-f", "sha=abc123", "-f", "commit_title=Başlık"],
        ["gh", "api", "--method", "DELETE", "repos/{owner}/{repo}/git/refs/heads/fiyat/guncelleme"],
    ]


@pytest.mark.parametrize("code", ["409", "405"])
def test_real_merge_pr_refused_raises_and_keeps_branch(monkeypatch, tmp_path, code):
    # 409: uç değişti (sha tutmadı); 405: birleşemez. Birleşme olmaz, dal silinmez, çağıran karar verir.
    calls = _Calls(fail={"/merge": f"Komut başarısız (1): gh api … HTTP {code}"})
    monkeypatch.setattr(fk, "_run", calls)
    with pytest.raises(RuntimeError, match=code):
        fk.GitHub(tmp_path, False, log=lambda m: None).merge_pr(16, "abc", "T", "fiyat/guncelleme")
    assert not any("DELETE" in c for c in calls.calls)


def test_real_merge_pr_branch_delete_failure_is_only_logged(monkeypatch, tmp_path):
    calls = _Calls(fail={"DELETE": "HTTP 422"})
    monkeypatch.setattr(fk, "_run", calls)
    logs = []
    fk.GitHub(tmp_path, False, log=logs.append).merge_pr(16, "abc", "T", "fiyat/guncelleme")
    assert any("silinemedi" in m for m in logs)


def test_real_merge_pr_dry_run_calls_nothing(monkeypatch, tmp_path):
    calls = _Calls()
    monkeypatch.setattr(fk, "_run", calls)
    fk.GitHub(tmp_path, True, log=lambda m: None).merge_pr(16, "abc", "T", "fiyat/guncelleme")
    assert calls.calls == []


def test_reading_date_comes_from_clock_not_from_tarih(tmp_path):
    # --tarih iki ayrı gün verse de aynı gün yapılan iki koşu iki gün sayılmaz.
    import datetime as dt

    clock = dt.datetime(2026, 11, 16, 7, 0, tzinfo=dt.timezone.utc)  # TR'de 10:00, 16 Kasım
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16", now=clock, reading_day=None)
    day_run(root, gh, git, "2026-11-17", now=clock + dt.timedelta(hours=2), reading_day=None)
    assert gh.merged == []
    texts = [gh.prs[0]["body"], *gh.comments.get(gh.prs[0]["number"], [])]
    assert {r.date for r in fk.parse_readings(texts)} == {"2026-11-16"}
    late = dt.datetime(2026, 11, 16, 22, 30, tzinfo=dt.timezone.utc)  # TR'de 17 Kasım 01:30
    day_run(root, gh, git, "2026-11-17", now=late, reading_day=None)
    assert len(gh.merged) == 1


def test_draft_pr_waits_without_hold_and_merges_when_undrafted(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16")
    number = gh.prs[0]["number"]
    gh.details[number] = {"isDraft": True}
    day_run(root, gh, git, "2026-11-17")
    assert gh.merged == [] and hold_titles(gh) == []
    assert len(gh.comments.get(number, [])) == 1  # okuma kaydı yine yazıldı
    gh.details[number] = {}
    day_run(root, gh, git, "2026-11-18")
    assert [m["number"] for m in gh.merged] == [number]


def test_hold_issue_says_only_lasting_reasons_open_it(tmp_path):
    root = make_root(tmp_path)
    gh, git = FakeGitHub(), FakeGit()
    day_run(root, gh, git, "2026-11-16", quote="sonra ayda ₺129")
    [body] = [b for t, b in gh.created_issues if t.startswith("Elle kontrol: fiyat PR'ı")]
    assert "taslak" in body and "okuma kaydı yazılmaz" in body
