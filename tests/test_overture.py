from prospect_intel.sources import overture


def row(i, name, hierarchy, websites=None, region=None, locality=None, lat=6.5, lon=3.4, **kw):
    return {
        "id": f"id{i}",
        "names": {"primary": name},
        "taxonomy": {"hierarchy": hierarchy},
        "websites": websites,
        "phones": ["+234 800 000 0000"],
        "addresses": [{"country": "NG", "region": region, "locality": locality, "freeform": "1 Test St"}],
        "confidence": kw.get("confidence", 0.8),
        "operating_status": kw.get("operating_status", "open"),
        "bbox": {"xmin": lon, "xmax": lon, "ymin": lat, "ymax": lat},
    }


BANK = ["services_and_business", "financial_service", "bank_or_credit_union"]
ROWS = [
    row(1, "Acme Bank", BANK, ["https://acmebank.example"], region="NG-LA"),
    row(2, "Acme Bank Ikeja", BANK, ["acmebank.example"], region="LA"),
    row(3, "Zuma Microfinance Bank", BANK, ["https://instagram.com/zuma", "zuma.example"], locality="Ikeja"),
    row(4, "Social Only Bank", BANK, ["https://wa.me/234800"], region="NG-LA"),
    row(5, "Garden Hospital", ["health_care", "hospital"], ["https://garden.example"], locality="Port Harcourt"),
    row(6, "Corner ATM", ["services_and_business", "financial_service", "atm"], ["https://atm.example"]),
    row(7, "Closed Clinic", ["health_care"], ["https://closed.example"], operating_status="permanently_closed"),
    row(8, "Wellguard HMO", ["services_and_business", "financial_service", "insurance_agency"],
        ["https://wellguard.example"], lat=9.07, lon=7.48),
    row(9, "Mama Put", ["food_and_drink", "restaurant"], ["https://food.example"], region="NG-LA"),
]


def test_classify():
    assert overture.classify(BANK, "Zuma MFB") == ("finance", "microfinance_bank")
    assert overture.classify(BANK, "Acme Bank") == ("finance", "commercial_bank")
    assert overture.classify(["health_care", "hospital"], "X") == ("health", "hospital")
    assert overture.classify(["health_care"], "Bright IVF Centre") == ("health", "fertility_clinic")
    assert overture.classify(["services_and_business", "financial_service", "insurance_agency"], "Wellguard HMO") == ("insurance", "hmo")
    assert overture.classify(["services_and_business", "financial_service", "atm"], "ATM") is None
    assert overture.classify(["food_and_drink", "restaurant"], "Mama Put") is None


def test_state_for():
    assert overture.state_for({"region": "NG-RI"}, None) == "Rivers"
    assert overture.state_for({"region": "FC"}, None) == "Abuja"
    assert overture.state_for({"region": "Lagos State"}, None) == "Lagos"
    assert overture.state_for({"locality": "Port Harcourt"}, None) == "Rivers"
    kano = {"xmin": 8.5, "xmax": 8.5, "ymin": 12.0, "ymax": 12.0}
    assert overture.state_for({}, kano) == "Kano"


def test_pick_website_skips_social_links():
    assert overture.pick_website(["https://wa.me/1", "www.instagram.com/x", "acme.example"]) == "https://acme.example"
    assert overture.pick_website(["https://linktr.ee/x"]) is None
    assert overture.pick_website(None) is None


def test_discover_groups_by_state_and_collapses_branches():
    found = overture.discover(rows=ROWS)
    got = sorted((r.city, r.sector, r.name, r.website) for r in found)
    assert got == [
        ("Abuja", "insurance", "Wellguard HMO", "https://wellguard.example"),
        ("Lagos", "finance", "Acme Bank", "https://acmebank.example"),
        ("Lagos", "finance", "Zuma Microfinance Bank", "https://zuma.example"),
        ("Rivers", "health", "Garden Hospital", "https://garden.example"),
    ]
    assert all(r.ref.startswith("overture:") for r in found)
    everything = overture.discover(["finance"], ["Lagos"], website_only=False, rows=ROWS)
    assert "Social Only Bank" in {r.name for r in everything}
