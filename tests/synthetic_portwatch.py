"""Small ArcGIS payloads with invented dates, observations, and events."""

from datetime import date

from backend.collectors.monitoring import portwatch as pw
from backend.collectors.monitoring import portwatch_global as global_pw

CATALOG = {
    "ports_daily": "83b1bbc7b3354c5fb1f40673bb8f852e",
    "ports_registry": "acc668d199d1472abaaf2467133d4ca4",
    "chokepoints_daily": "3da2b9ca97684916b75c4013f95d18ab",
    "chokepoints_registry": "fa9a5800b0ee4855af8b2944ab1e07af",
    "disruptions": "d9b37bf4b2104c85aebdcc0c1d8a2ab7",
}

PORTS = [
    dict(
        port_id="port1091",
        port_name="Ras Tanura",
        iso3="SAU",
        role="crude_export",
        region_id="persian_gulf",
    ),
    dict(
        port_id="port526",
        port_name="Juaymah",
        iso3="SAU",
        role="crude_export",
        region_id="persian_gulf",
    ),
    dict(
        port_id="port2164",
        port_name="Kharg Island",
        iso3="IRN",
        role="crude_export",
        region_id="persian_gulf",
    ),
    dict(
        port_id="port482",
        port_name="Hualien",
        iso3="TWN",
        role="crude_import",
        region_id="taiwan",
    ),
]


def port_attributes(port):
    return dict(
        portid=port["port_id"],
        portname=port["port_name"],
        ISO3=port["iso3"],
        country={"SAU": "Saudi Arabia", "IRN": "Iran", "TWN": "Taiwan"}[port["iso3"]],
    )


def layer(fields, item=""):
    return dict(
        serviceItemId=item,
        maxRecordCount=250,
        objectIdField="ObjectId",
        fields=[
            dict(name=name, type="esriFieldType" + kind)
            for name, kind in fields.items()
        ],
        advancedQueryCapabilities={"supportsPagination": True},
        editingInfo={"dataLastEditDate": 1_780_000_000_000},
    )


def daily_layer(metrics, item="", identity=("country", "ISO3")):
    fields = dict(
        date="DateOnly",
        year="Integer",
        month="Integer",
        day="Integer",
        portid="String",
        portname="String",
        ObjectId="OID",
    )
    fields.update(dict.fromkeys(identity, "String"))
    fields.update(dict.fromkeys(metrics, "Double"))
    return layer(fields, item)


def daily_row(port, day, i=0):
    day = date.fromisoformat(day)
    row = dict(
        port_attributes(port),
        date=day.isoformat(),
        year=day.year,
        month=day.month,
        day=day.day,
        ObjectId=i + 1,
    )
    for base, scale in (("portcalls", 1), ("import", 10), ("export", 30)):
        parts = {category: 0 for category in pw.CATEGORIES[:4]}
        for category, value in parts.items():
            row[f"{base}_{category}"] = value
        row[f"{base}_cargo"] = sum(parts.values())
        row[f"{base}_tanker"] = (1 + i) * scale
        row[base] = row[f"{base}_cargo"] + row[f"{base}_tanker"]
    return row


def global_catalog():
    layers = {}
    for spec in global_pw.SPECS.values():
        daily, registry = CATALOG[spec.daily_item], CATALOG[spec.registry_item]
        layers[daily] = daily_layer(spec.fields, daily, spec.identity)
        layers[registry] = layer({"ObjectId": "OID"}, registry)
    event_item = CATALOG["disruptions"]
    layers[event_item] = layer(
        {
            k: types[0].removeprefix("esriFieldType")
            for k, types in global_pw.DISRUPTION_NATIVE.items()
        },
        event_item,
    )
    result = {}
    for name, item in CATALOG.items():
        url = (
            "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
            f"synthetic_{name}/FeatureServer"
        )
        result[item] = dict(
            item={
                "properties": dict(
                    url=url, access="public", owner="IMF-portwatch_imf_dataviz"
                )
            },
            service={"tables": [{"id": 0}]},
            layer=layers[item],
        )
    return result


def event(event_id, event_type, assets, object_id):
    return dict.fromkeys(global_pw.DISRUPTION_NATIVE) | dict(
        eventid=event_id,
        eventtype=event_type,
        eventname="Synthetic disruption",
        htmlname="Synthetic disruption",
        alertlevel="GREEN",
        country="Example",
        fromdate=1_779_000_000_000,
        editdate=1_780_000_000_000,
        affectedports=assets,
        n_affectedports=len(assets.split(";")),
        ObjectId=object_id,
    )
