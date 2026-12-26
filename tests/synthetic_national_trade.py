"""Minimal national trade mappings for offline tests."""


def national_trade_config():
    return {
        "start": "2012-01",
        "priority_partners": ["RU", "SA", "US"],
        "japan": {"index": "https://www.e-stat.go.jp/fixture"},
        "india": {"base": "https://tradestat.commerce.gov.in/fixture"},
        "sources": {
            source: {"status": "unavailable", "detail": "Test provider"}
            for source in ("Japan Customs", "Korea Customs", "India TradeStat")
        },
        "korea": {
            "classification_profiles": [
                {
                    "year": 2026,
                    "codes": {
                        "2710193000": {
                            "product": "diesel_gasoil",
                            "label": "Test diesel code",
                        }
                    },
                    "sha256": "fixture-hash",
                    "source": "https://www.data.go.kr/fixture",
                }
            ]
        },
    }
