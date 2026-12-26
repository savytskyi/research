"""Public country response and petroleum partner compatibility."""

from hashlib import sha256
import json

import pytest

from backend.collectors.petroleum_trade.normalize import census_country
from backend.markets.energy.countries import countries, country


def test_country_responses_keep_all_pre_cldr_fields_and_values():
    # Digest the complete ordered API rows, excluding file provenance metadata.
    rows = countries()
    assert len(rows) == 249
    assert sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest() == (
        "9653a9a11ed895f3468f84c59997d21e548fdab00ba11ec75da85e054ef29514"
    )


def test_regions_aliases_and_petroleum_joins():
    assert census_country("KOREA, SOUTH") == country("KOR")
    assert country("Russian Federation") == country("ru")
    assert country("TWN")["subregion"] == "Eastern Asia"
    assert country("BR")["subregion"] == "Latin America and the Caribbean"
    assert country("FM")["subregion"] == "Micronesia"
    assert country("NG")["subregion"] == "Sub-Saharan Africa"
    assert country("AQ")["region"] == "Antarctica"
    with pytest.raises(ValueError, match="Unmapped"):
        country("USSR")
