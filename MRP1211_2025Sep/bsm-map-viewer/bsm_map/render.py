"""Render BSM tracks to a standalone Leaflet HTML map.

Background: Esri World Imagery (satellite) by default, with Esri World Street Map and
OpenStreetMap as alternatives and an Esri road-label overlay. OpenStreetMap's own tile
servers refuse pages opened as local files, so they are not the default.
"""

import html
import json
from pathlib import Path
from typing import Iterable, List, Optional

ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services"
ESRI_ATTR = "Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community"
VEHICULAR = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
             "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link", "living_street"}
PALETTE = ["#ef4444", "#3b82f6", "#22c55e", "#f59e0b", "#a855f7", "#06b6d4", "#ec4899", "#84cc16", "#f97316", "#14b8a6"]


def load_osm_ways(paths: Iterable[Path]) -> List[dict]:
    """Vehicular ways from Overpass JSON saved with `out geom;`."""
    ways = {}
    for path in paths:
        try:
            elements = json.loads(Path(path).read_text(encoding="utf-8"))["elements"]
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(f"{path}: not Overpass JSON with 'elements' ({e})") from None
        for e in elements:
            tags = e.get("tags", {})
            if e.get("type") == "way" and tags.get("highway") in VEHICULAR and "geometry" in e:
                ways[e["id"]] = {"name": html.escape(tags.get("name", "")), "oneway": tags.get("oneway", "no"),
                                 "coords": [[round(g["lat"], 7), round(g["lon"], 7)] for g in e["geometry"]]}
    return list(ways.values())


def render_html(tracks: List[dict], out: Path, title: str, markers: Optional[List[dict]] = None,
                osm_ways: Optional[List[dict]] = None, point_every: int = 10, gap_s: float = 5.0) -> None:
    """tracks: [{label, color, points: [{lat, lon, i, t, v, h, c, s}]}]. Lines break where
    consecutive timestamps are more than gap_s apart."""
    data = json.dumps({"tracks": tracks, "markers": markers or [], "ways": osm_ways or [],
                       "every": max(1, point_every), "gap": gap_s}, separators=(",", ":")).replace("</", "<\\/")  # safe inside <script>
    tile = "{maxZoom: 21, maxNativeZoom: 19, attribution: '" + ESRI_ATTR + "'}"
    page = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
html,body,#map{{height:100%;margin:0}}
.panel{{position:absolute;top:10px;right:10px;z-index:1000;background:#fff;padding:8px 10px;border-radius:6px;
box-shadow:0 1px 4px rgba(0,0,0,.3);font:13px/1.4 system-ui,sans-serif;max-width:340px}}
.panel h3{{margin:0 0 6px;font-size:14px}}
.sw{{display:inline-block;width:18px;height:4px;margin-right:6px;vertical-align:middle}}
</style></head><body>
<div id="map"></div>
<div class="panel"><h3>{html.escape(title)}</h3><div id="legend"></div>
<div style="margin-top:6px;color:#555">&#9679; start &nbsp; &#9632; end &nbsp; click points for details</div></div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const DATA = {data};
const map = L.map('map');
const baseLayers = {{
  'Satellite (Esri)': L.tileLayer('{ESRI}/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}', {tile}),
  'Streets (Esri)': L.tileLayer('{ESRI}/World_Street_Map/MapServer/tile/{{z}}/{{y}}/{{x}}', {tile}),
  'OpenStreetMap (blocked for local files)': L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png',
    {{maxZoom: 21, maxNativeZoom: 19, attribution: '&copy; OpenStreetMap contributors'}}),
}};
baseLayers['Satellite (Esri)'].addTo(map);
const overlays = {{'Road labels (Esri)': L.tileLayer('{ESRI}/Reference/World_Transportation/MapServer/tile/{{z}}/{{y}}/{{x}}',
  {{maxZoom: 21, maxNativeZoom: 19, opacity: 0.8}}).addTo(map)}};
if (DATA.ways.length) {{
  const g = L.layerGroup().addTo(map);
  DATA.ways.forEach(w => L.polyline(w.coords, {{color: '#ffffff', weight: 1.5, opacity: 0.9, dashArray: '4 4'}})
    .bindTooltip(w.name + (w.oneway === 'yes' ? ' (one-way)' : '')).addTo(g));
  overlays['Street centerlines (OSM)'] = g;
}}
const fmt = p => [p.t ? 'time ' + new Date(p.t * 1000).toISOString().replace('T', ' ').slice(0, 23) + ' UTC' : null,
  'BSM #' + p.i, 'msgCnt ' + p.c + ' &middot; secMark ' + p.s,
  'speed ' + (p.v === null ? 'n/a' : p.v.toFixed(2) + ' m/s') + ' &middot; heading ' + (p.h === null ? 'n/a' : p.h.toFixed(1) + '&deg;'),
  p.lat.toFixed(7) + ', ' + p.lon.toFixed(7)].filter(Boolean).join('<br>');
let bounds = null;
const legend = document.getElementById('legend');
DATA.tracks.forEach(t => {{
  const g = L.layerGroup().addTo(map), ll = t.points.map(p => [p.lat, p.lon]), segs = [[]];
  t.points.forEach((p, k) => {{  // break the line where the capture has a gap
    const q = t.points[k - 1];
    if (q && p.t !== null && q.t !== null && p.t - q.t > DATA.gap) segs.push([]);
    segs[segs.length - 1].push([p.lat, p.lon]);
  }});
  L.polyline(segs, {{color: t.color, weight: 3, opacity: 0.95}}).bindTooltip(t.label).addTo(g);
  t.points.forEach((p, k) => {{
    if (k % DATA.every) return;
    L.circleMarker([p.lat, p.lon], {{radius: 3, color: t.color, weight: 1, fillOpacity: 0.8}})
      .bindPopup('<b>' + t.label + '</b><br>' + fmt(p)).addTo(g);
  }});
  const a = t.points[0], b = t.points[t.points.length - 1], d = 0.00004;
  L.circleMarker([a.lat, a.lon], {{radius: 7, color: '#000', weight: 2, fillColor: t.color, fillOpacity: 1}})
    .bindPopup('<b>' + t.label + '</b> start<br>' + fmt(a)).addTo(g);
  L.rectangle([[b.lat - d, b.lon - d * 1.35], [b.lat + d, b.lon + d * 1.35]], {{color: '#000', weight: 2, fillColor: t.color, fillOpacity: 1}})
    .bindPopup('<b>' + t.label + '</b> end<br>' + fmt(b)).addTo(g);
  bounds = bounds ? bounds.extend(L.latLngBounds(ll)) : L.latLngBounds(ll);
  const key = '<span class="sw" style="background:' + t.color + '"></span>' + t.label;
  overlays[key] = g;
  legend.insertAdjacentHTML('beforeend', '<div>' + key + ' &middot; ' + t.points.length + ' BSMs</div>');
}});
DATA.markers.forEach(m => L.marker([m.lat, m.lon]).bindTooltip(m.label, {{permanent: true, direction: 'top', offset: [-15, -12]}}).addTo(map));
if (bounds) map.fitBounds(bounds.pad(0.1)); else map.setView([0, 0], 2);
L.control.layers(baseLayers, overlays, {{collapsed: false, position: 'bottomright'}}).addTo(map);
L.control.scale().addTo(map);
</script></body></html>
"""
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(page, encoding="utf-8")
