"""
Cycling Level of Traffic Stress (LTS) network.

Optional GHSCI analysis step, gated by the region configuration flag
``cycling_indicators: true``.  Classifies every routable edge in the ``edges`` table
with a Level of Traffic Stress (LTS 1-4) and an additive LTS impedance, following the
Global Cycling Indicators manuscript (LTS classification Table 1; two-component
impedance, section 2.2) and porting the prior R implementation.

Columns added to ``edges``:
    bike_facility    text   cycling infrastructure class
    maxspeed_kmh     float  parsed / imputed speed limit (km/h)
    adt              float  assumed average daily traffic (by road hierarchy; a region
                            may override it -- ``cycling_indicators.traffic_volume``)
    lvl_traf_stress  int    Level of Traffic Stress, 1 (low) to 4 (high)
    lts_imped        float  forward LTS impedance (m): link (length*(imped-1)) + 'to'-node
    cost_dist        float  geometric reachability cost: length (ridable), length*dismount
                            _weight (walked footway) -- the manuscript step-1 distance budget
    cost_lts         float  forward danger-weighted cost: length*danger (LTS3-4) + lts_imped;
                            walked footway = length*dismount_weight
    cost_lts_reverse float  as cost_lts but with the 'from'-node intersection penalty
    bike_permitted   bool   cycling permitted on the edge (ridable)
    foot_dismount    bool   walkable-but-not-ridable footway/path/pedestrian (LTS 1); routable
                            at the walked (dismount-weighted) cost

Staircases and corridors (``NO_DISMOUNT_HIGHWAYS``) are barred from both flags by testing the
*raw*, possibly list-valued OSM ``highway`` tag rather than the single class
``_pick_highway`` resolves it to, unless the way carries a ``ramp:bicycle`` -- see
``NO_CYCLE_DEFAULT`` and ``NO_DISMOUNT_HIGHWAYS`` below.

Stress classification is not direction-specific, so each street keeps a single row (the
R one-way edge expansion and its ADT halving are omitted; the halving cancelled out in
the R LTS thresholds, so the LTS results are unchanged).  Route *legality* is
direction-specific, however: riding against a one-way street is not a route.  One-way
streets are therefore given directed traversal costs (see ``add_directed_costs``):

    bike_oneway      bool   the one-way restriction applies to a person riding
    bike_fwd_from_to bool   the legal riding direction runs "from" -> "to"
    cost_dist_ft/_tf float  cost_dist for "from"->"to" / "to"->"from" travel
    cost_lts_ft/_tf  float  the stress penalty cost, likewise
    cost_ride_ft/_tf float  cost_dist where the link can be *ridden* that way, else -1

A negative cost means "no arc in this direction" (the pgRouting convention).  Travel
against a one-way is governed by ``cycling_indicators.contraflow``: ``dismount`` (the
default; walk the bike, length x dismount_weight), ``prohibit`` (no arc) or ``permit``
(ignore one-way restrictions, reproducing the earlier undirected results exactly).

To run independently:  python subprocesses/_cycling_lts_network.py <codename>
"""

import os
import sys
import time

import ghsci
import numpy as np
import pandas as pd
from script_running_log import script_running_log
from sqlalchemy import text

# --- Methodology constants (manuscript Table 1; R addLTSAssumedTraffic.R) -----------

LOCAL = ['residential', 'road', 'unclassified', 'living_street', 'service']
TERTIARY = ['tertiary', 'tertiary_link']
SECONDARY = ['secondary', 'secondary_link']
PRIMARY = ['primary', 'primary_link']

# Off-road / non-motorised highway classes -> LTS 1 regardless of speed.
OFFROAD = ['cycleway', 'track', 'pedestrian', 'footway', 'path', 'corridor', 'steps']

# Assumed average daily traffic (ADT) by road hierarchy, as full two-way volumes.
# A region may override these (``cycling_indicators.traffic_volume``), by group or by
# individual highway class; see ``load_adt_defaults``.  Only the classes in these three
# groups carry an ADT the LTS rules read, so an override for any other class (primary,
# trunk, ...) has no effect on the classification.
ADT_BY_GROUP = {'local': 750.0, 'tertiary': 3000.0, 'secondary': 10000.0}
ADT_GROUPS = {'local': LOCAL, 'tertiary': TERTIARY, 'secondary': SECONDARY}

# Speed (km/h) at or below which a low-volume local street in mixed traffic is LTS 1
# rather than LTS 2.  30 km/h is the manuscript/Mekuria-Furth-Nixon value and the
# default.  A region may raise it (``cycling_indicators.lts_rules.
# mixed_traffic_lts1_speed``) where local evidence says streets at that speed ride as
# all-ages-and-abilities: US residential streets are typically posted 25 mph
# (40 km/h) but are calm and low-volume, so a US validator may reasonably read them
# as LTS 1.  Raising it moves streets between LTS 1 and LTS 2 and so changes only the
# strictest ``lts1`` measure; ``low_stress`` (LTS <= 2) cannot move.  Record any
# change in the region's validation provenance -- results are not directly comparable
# with regions using the default.
MIXED_TRAFFIC_LTS1_SPEED = 30.0

# Global default speed limits (km/h) by highway type, used where OSM ``maxspeed`` is
# missing.  Standard prototype mapping (mirrors cyclingIndicators/data/speed.csv);
# replace with a per-region ``hwy_speeds`` configuration block for published analyses
# (see GHSCI_INTEGRATION_PLAN.md section 5.2).
DEFAULT_SPEED_KMH = {
    'motorway': 100,
    'motorway_link': 80,
    'trunk': 80,
    'trunk_link': 70,
    'primary': 70,
    'primary_link': 55,
    'secondary': 55,
    'secondary_link': 50,
    'tertiary': 50,
    'tertiary_link': 40,
    'residential': 40,
    'road': 40,
    'unclassified': 40,
    'living_street': 30,
    'service': 25,
    'services': 25,
    'busway': 30,
    'bridleway': 20,
    'bus_stop': 25,
}

# Highway classes on which cycling is not permitted (prototype default; promote to a
# per-region configuration option to reflect local rules).
#
# Members that are also in ``NO_DISMOUNT_HIGHWAYS`` are matched against every token of the
# *raw* OSM ``highway`` tag; the rest keep the original test against the single class
# ``_pick_highway`` resolves it to.  OSMnx merges ways when simplifying, so an edge that is
# partly a staircase carries a list-valued tag such as "['footway', 'steps']"; because
# ``steps`` and ``corridor`` sit last in ``HIGHWAY_PRIORITY`` such an edge always resolved
# to the other class and the ban never fired (866 of Wuerzburg's 10,288 ``foot_dismount``
# edges were part staircase, and 126 more were ridable purely because
# "['residential', 'steps']" resolved to ``residential``).  A partly-barred edge is barred:
# the rider still meets the staircase.
NO_CYCLE_DEFAULT = ['steps', 'corridor']

# Highway classes a bike cannot even be *pushed* along, so they are excluded from
# ``foot_dismount`` as well as from riding.  Deliberately NOT the configurable
# ``no_cycle`` list: a region may ban *riding* on footways/paths (Wuerzburg's config does
# exactly that), and dismount exists precisely to let the rider walk the bike there.  Only
# these two classes are impassable on foot with a bike.
NO_DISMOUNT_HIGHWAYS = ['steps', 'corridor']

# ``ramp:bicycle`` values meaning the staircase carries a wheeling ramp the rider can push
# the bike up, which exempts it from the ``no_cycle`` ban.  The side values mean "ramp
# present, on this side".  ``separate`` is NOT positive -- it means the ramp is mapped as
# its own way, so this way still has none.  Generic ``ramp=yes`` is deliberately ignored:
# it may be a wheelchair switchback or stroller ramp that a bicycle cannot use.
BIKE_RAMP_VALUES = {'yes', 'left', 'right', 'both'}

# ``motor_vehicle`` (or ``motorcar``) values that mean general through-traffic is not
# permitted -- the edge carries only local access (or no) motor traffic and so behaves
# as a low-stress local street regardless of its posted speed.  Following the manuscript
# and the prior R treatment, such edges are assigned a local speed cap and local ADT so
# they classify LTS 1-2 (e.g. an ``unclassified`` lane tagged ``motor_vehicle=destination``
# -> 30 km/h, LTS 1).  ``permissive`` / ``yes`` / ``designated`` are NOT restrictions.
MOTOR_RESTRICTED_VALUES = {
    'no', 'destination', 'private', 'customers', 'permit', 'delivery',
    'agricultural', 'forestry', 'agricultural;forestry', 'forestry;agricultural',
    'restricted',
}
MOTOR_LOCAL_SPEED_KMH = 30.0

# Per-LTS buffer distances (m) and impedance multipliers (Jafari et al.; manuscript
# section 2.2).  ``LTS_IMPED`` scales the intersection-crossing penalty by the crossing
# link's stress; the link-based stress of routing is carried by ``DANGER_WEIGHT`` below
# (matching the R reference's ``length_weighted``), not a separate per-link multiplier.
LTS_BUFFER = {1: 0.0, 2: 5.0, 3: 10.0, 4: 25.0}
LTS_IMPED = {1: 1.0, 2: 1.05, 3: 1.10, 4: 1.15}

# Danger weighting applied to the geometric length of higher-stress (LTS 3-4) links in
# the routing cost, following the manuscript (section 2.4) and the R reference: LTS 1-2
# cost = length + intersection impedance; LTS 3-4 cost = length * 1.25 + impedance.  This
# makes stressful links "effectively longer" so low-stress routes are preferred, while
# still allowing high-stress links where needed for connectivity.
DANGER_WEIGHT = 1.25

# Dismount weighting for walkable-but-not-ridable ways (footway / path / pedestrian; all
# LTS 1).  A rider may dismount and walk the bike along these to reach the network or a
# destination (e.g. a sample point or park entrance sitting on a footway), so rather than
# hard-excluding them (which strands such points) they are routable, with the *walked*
# distance counted toward the accessibility threshold.  The distance is scaled by
# ``dismount_weight`` to reflect that walking is slower than cycling: the default 3.0
# approximates walking (~5 km/h) against cycling (~15 km/h), so 1 m walked consumes ~3 m of
# the distance budget.  Configurable via ``cycling_indicators.dismount_weight`` (set to 1.0
# to count walked distance 1:1, e.g. for efficiency evaluation).  Efficiency is handled by
# the banded accessibility routing, not by a punitive weight or a hard distance cap.
DISMOUNT_WEIGHT = 3.0

# Highway classes that are not ridable but are walkable (dismount).  All classify as LTS 1
# (off-road).  ``steps`` and ``corridor`` are excluded -- impractical to walk a bike -- via
# the raw-tag ``NO_DISMOUNT_HIGHWAYS`` test, so a "['footway', 'steps']" edge is not a
# dismount way unless the staircase carries a ``ramp:bicycle`` (see BIKE_RAMP_VALUES).
DISMOUNT_HIGHWAYS = ['footway', 'path', 'pedestrian']

# Treatment of travel against a one-way street (``cycling_indicators.contraflow``).
#   dismount  the rider gets off and walks the bike against the flow, as on a footway:
#             length x dismount_weight in the measures that allow dismount, and no arc
#             in the ridden-throughout measure.  The default.
#   prohibit  no arc in any measure -- the strict bound.
#   permit    one-way restrictions are ignored, which reproduces the undirected routing
#             used before one-way streets were accounted for (the regression baseline).
CONTRAFLOW_MODES = ('dismount', 'prohibit', 'permit')
CONTRAFLOW_DEFAULT = 'dismount'
DIRECTED_COST_COLUMNS = [
    'cost_dist_ft', 'cost_dist_tf', 'cost_lts_ft', 'cost_lts_tf',
    'cost_ride_ft', 'cost_ride_tf',
]
# pgRouting reads a negative cost as "this edge has no arc in this direction"; the
# in-memory engine drops such arcs to match (setup_sp.graph_from_edge_arrays)
NO_ARC = -1.0

# OSM ``oneway`` values (OSMnx stores a boolean; other writers may store the tag)
ONEWAY_TRUE = {'true', 't', 'yes', '1', '-1', 'reverse'}
# Per-way tags that lift a one-way restriction for a person riding.  Contraflow cycling
# is tagged several ways: an explicit ``oneway:bicycle=no``; the older ``cycleway=
# opposite*`` family; or a cycle lane/track on a one-way street that is itself two-way
# (``cycleway:<side>:oneway=no``) or runs against the flow (``=-1``).
ONEWAY_BICYCLE_NO = {'no', 'false', '0'}
CYCLEWAY_KEYS = ['cycleway', 'cycleway_left', 'cycleway_right', 'cycleway_both']
CYCLEWAY_ONEWAY_KEYS = [
    'cycleway_oneway', 'cycleway_left_oneway', 'cycleway_right_oneway',
    'cycleway_both_oneway',
]
CYCLEWAY_CONTRAFLOW = {'no', 'false', '0', '-1', 'reverse'}
BICYCLE_BACKWARD_YES = {'yes', 'designated', 'permissive', 'official'}
# OSM key -> column alias for the tags ``load_bike_oneway`` reads from the hstore
ONEWAY_TAG_KEYS = {
    'oneway:bicycle': 'oneway_bicycle',
    'bicycle:backward': 'bicycle_backward',
    'cycleway': 'cycleway',
    'cycleway:left': 'cycleway_left',
    'cycleway:right': 'cycleway_right',
    'cycleway:both': 'cycleway_both',
    'cycleway:oneway': 'cycleway_oneway',
    'cycleway:left:oneway': 'cycleway_left_oneway',
    'cycleway:right:oneway': 'cycleway_right_oneway',
    'cycleway:both:oneway': 'cycleway_both_oneway',
}

# Cycling infrastructure that counts as separated for the strict ``lts0`` measure
# (_cycling_accessibility.MEASURES): a cycle-only path (``bikepath``: highway=cycleway
# with foot=no) or a cycle track beside a road (``separated_lane``: cycleway=track).
# ``shared_path`` -- a cycleway without foot=no, or a footway/track signed for cycling
# with no motor traffic -- is shared with pedestrians and deliberately excluded.  The
# measure further requires LTS 1, so a cycle track counts only beside a road of up to
# 50 km/h (assign_lts).
SEPARATED_FACILITIES = ('bikepath', 'separated_lane')

# Highway value priority (highest capacity first) for resolving list-like OSM tags
# such as "['residential', 'service']" -> 'residential'.
HIGHWAY_PRIORITY = [
    'trunk', 'trunk_link', 'primary', 'primary_link', 'secondary',
    'secondary_link', 'tertiary', 'tertiary_link', 'unclassified', 'road',
    'residential', 'living_street', 'service', 'track', 'path',
    'pedestrian', 'footway', 'steps', 'corridor',
]


def cycling_config(r):
    """Return the region's cycling-indicators config dict, or None if disabled.

    ``cycling_indicators`` in the region YAML may be ``true`` (enabled with defaults),
    a mapping of options, or absent / ``false`` (disabled).
    """
    cfg = r.config.get('cycling_indicators')
    if cfg in (None, False):
        return None
    if cfg is True:
        return {}
    return cfg


def _data_path(path):
    """Resolve a config-relative data path under process/data."""
    return os.path.join(ghsci.folder_path, 'process', 'data', path)


def load_speed_defaults(speed_config):
    """Per-highway default speeds (km/h) from config, over the built-in table.

    A CSV (columns ``highway``, ``default_maxspeed``) if ``defaults_csv`` is set, or an
    inline ``defaults`` mapping, is layered **on top of** the built-in global defaults
    rather than replacing it.  This guarantees that highway classes the region omits
    (e.g. ``unclassified``, ``*_link``, ``busway``) still receive a sensible speed
    instead of falling through to NaN -> LTS 4.
    """
    speed_config = speed_config or {}
    defaults = dict(DEFAULT_SPEED_KMH)
    if speed_config.get('defaults_csv'):
        df = pd.read_csv(_data_path(speed_config['defaults_csv']))
        df['highway'] = df['highway'].astype(str).str.strip().str.lower()
        speeds = pd.to_numeric(df['default_maxspeed'], errors='coerce')
        defaults.update(dict(zip(df['highway'], speeds)))
    elif speed_config.get('defaults'):
        defaults.update({
            str(k).strip().lower(): v
            for k, v in speed_config['defaults'].items()
        })
    return defaults


def _adt_value(key, value):
    """A configured ADT as a non-negative float, or exit naming the bad entry."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = np.nan
    if not np.isfinite(number) or number < 0:
        sys.exit(
            f"cycling_indicators.traffic_volume: ADT for '{key}' must be a "
            f'non-negative number of vehicles per day (got {value!r}).',
        )
    return number


def load_adt_defaults(adt_config):
    """Assumed ADT per highway class, with any region overrides applied.

    Returns ``(adt_by_highway, overrides)``.  ``adt_by_highway`` maps each highway class
    to its assumed full two-way ADT; ``overrides`` is the validated mapping the region
    configured (empty when it configured none, in which case ``adt_by_highway`` is
    exactly the built-in ``ADT_BY_GROUP`` assumption).

    ``cycling_indicators.traffic_volume`` may give a CSV (``defaults_csv``, columns
    ``highway`` and ``default_adt``) and/or an inline ``defaults`` mapping; inline
    entries are applied over the CSV.  A key is either a group of ``ADT_GROUPS``
    (``local``, ``tertiary``, ``secondary``), which sets every class in the group, or a
    single highway class, which wins over its group -- so ``tertiary: 4000`` sets
    ``tertiary`` and ``tertiary_link``, and ``tertiary_link: 2000`` then sets the link
    alone.  Classes the region does not mention keep the built-in assumption.
    """
    adt_config = adt_config or {}
    overrides = {}
    if adt_config.get('defaults_csv'):
        df = pd.read_csv(_data_path(adt_config['defaults_csv']))
        for key, value in zip(df['highway'], df['default_adt']):
            key = str(key).strip().lower()
            overrides[key] = _adt_value(key, value)
    for key, value in (adt_config.get('defaults') or {}).items():
        key = str(key).strip().lower()
        overrides[key] = _adt_value(key, value)

    groups = dict(ADT_BY_GROUP)
    groups.update({k: v for k, v in overrides.items() if k in ADT_GROUPS})
    adt_by_highway = {
        cls: groups[group] for group, classes in ADT_GROUPS.items() for cls in classes
    }
    by_class = {k: v for k, v in overrides.items() if k not in ADT_GROUPS}
    adt_by_highway.update(by_class)
    read = {cls for classes in ADT_GROUPS.values() for cls in classes}
    unused = sorted(set(by_class) - read)
    if unused:
        print(
            f'  - WARNING: traffic_volume sets ADT for {unused}, which the LTS rules '
            'do not read (only local, tertiary and secondary classes carry an ADT '
            'threshold); these values have no effect on the classification.',
        )
    return adt_by_highway, overrides


def _zone_matched_edges(r, tmp, zone):
    """Return the set of edge ogc_fids matched to a (PostGIS) speed-zone geometry.

    ``overlap`` (default, R "bufferRatio"): an edge qualifies when at least
    ``overlap_threshold`` (default 0.5) of its buffered footprint (``edge_buffer`` m,
    default max(5, buffer/2)) lies within the zone.  ``intersects`` / ``within`` are
    the cruder ST_Intersects / ST_Within predicates.
    """
    method = zone.get('method', 'overlap')
    if method == 'overlap':
        buffer = zone.get('buffer')
        edge_buffer = zone.get('edge_buffer')
        if edge_buffer is None:
            edge_buffer = max(5.0, float(buffer) / 2.0) if buffer else 5.0
        threshold = float(zone.get('overlap_threshold', 0.5))
        sql = (
            f'SELECT e.ogc_fid FROM edges e JOIN {tmp} z '
            f'ON ST_Intersects(e.geom, z.geom) WHERE '
            f'ST_Area(ST_Intersection(ST_Buffer(e.geom, {edge_buffer}), z.geom)) '
            f'/ NULLIF(ST_Area(ST_Buffer(e.geom, {edge_buffer})), 0) >= {threshold}'
        )
    elif method == 'within':
        sql = (
            f'SELECT e.ogc_fid FROM edges e JOIN {tmp} z '
            f'ON ST_Within(e.geom, z.geom)'
        )
    else:
        sql = (
            f'SELECT e.ogc_fid FROM edges e JOIN {tmp} z '
            f'ON ST_Intersects(e.geom, z.geom)'
        )
    return set(r.get_df(sql)['ogc_fid'])


def apply_speed_zones(r, edges, zones):
    """Override edge speeds (km/h) for edges matched to configured speed zones.

    Ports the R assignBufferSpeed.  Each zone is a polygon or line dataset
    (geojson / gpkg) under process/data; lines are buffered into a polygon via the
    ``buffer`` (m) option and the zone is unioned before matching (see
    ``_zone_matched_edges`` for the ``overlap`` / ``intersects`` / ``within`` methods).

    By default only edges whose OSM ``maxspeed`` was missing are overridden
    (``apply_to: missing``, the R behaviour, preserving tagged speeds); set
    ``apply_to: all`` to override every matched edge.
    """
    import geopandas as gpd

    srid = r.config['crs']['srid']
    osm_missing = pd.Series(
        parse_speed_kmh(edges['maxspeed']), index=edges.index,
    ).isna()

    for i, zone in enumerate(zones):
        gdf = gpd.read_file(_data_path(zone['data']), layer=zone.get('layer'))
        gdf = gdf.to_crs(epsg=srid)
        if zone.get('buffer'):
            gdf['geometry'] = gdf.geometry.buffer(float(zone['buffer']))
        try:
            merged = gdf.geometry.union_all()
        except AttributeError:
            merged = gdf.geometry.unary_union
        zone_gdf = gpd.GeoDataFrame({'geom': [merged]}, geometry='geom', crs=gdf.crs)
        tmp = f'_cycle_speed_zone_{i}'
        with r.engine.connect() as conn:
            zone_gdf.to_postgis(tmp, conn, if_exists='replace', index=False)
        with r.engine.begin() as conn:
            conn.execute(text(f'CREATE INDEX ON {tmp} USING GIST (geom)'))

        matched = _zone_matched_edges(r, tmp, zone)
        with r.engine.begin() as conn:
            conn.execute(text(f'DROP TABLE IF EXISTS {tmp}'))

        mask = edges['ogc_fid'].isin(matched)
        if zone.get('apply_to', 'missing') == 'missing':
            mask = mask & osm_missing
        edges.loc[mask, 'maxspeed_kmh'] = float(zone['speed'])
        print(
            f'  - speed zone {i} ({zone["data"]}, method='
            f'{zone.get("method", "overlap")}, apply_to='
            f'{zone.get("apply_to", "missing")}): {int(mask.sum())} edges set '
            f'to {zone["speed"]} km/h',
        )
    return edges


def _lower(series):
    """Lower-case, strip and stringify a column, NaN-safe."""
    return series.astype('string').str.strip().str.lower()


def _tag_tokens(value):
    """Split a (possibly list-like) OSM tag value into its lower-cased tokens.

    OSMnx records a merged way's tag as the string repr of a list, e.g.
    "['residential', 'service']" -> ``['residential', 'service']``.  A plain scalar
    yields a single-item list; a missing value yields ``[]``.
    """
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return []
    text_value = str(value).strip().lower()
    if not text_value or text_value == '<na>':
        return []
    if text_value.startswith('['):
        return [
            t.strip().strip("'\"")
            for t in text_value.strip('[]').split(',')
            if t.strip()
        ]
    return [text_value]


def _has_class(series, classes):
    """Boolean Series: does any token of each raw tag value fall in ``classes``?"""
    wanted = set(classes)
    return series.map(
        lambda v: bool(wanted.intersection(_tag_tokens(v))),
    ).astype(bool)


def _raw_highway(edges):
    """The raw (pre-resolution) OSM highway tag.

    ``compute_cycling_lts`` preserves it as ``highway_osm`` before overwriting
    ``highway`` with the single resolved class; callers that build an edges frame
    directly (unit tests) simply pass ``highway``.
    """
    return edges['highway_osm'] if 'highway_osm' in edges else edges['highway']


def _pick_highway(value):
    """Resolve a (possibly list-like) OSM highway value to a single class.

    Mirrors R createCycleway: a ``cycleway`` value takes precedence; otherwise the
    highest-capacity class in a merged tag (e.g. "['residential', 'service']") is
    chosen by the priority order.
    """
    tokens = _tag_tokens(value)
    if not tokens:
        return None
    if 'cycleway' in tokens:
        return 'cycleway'
    ranked = [
        (HIGHWAY_PRIORITY.index(t) if t in HIGHWAY_PRIORITY else len(HIGHWAY_PRIORITY), t)
        for t in tokens
    ]
    return min(ranked)[1] if ranked else None


def parse_speed_kmh(series):
    """Parse an OSM ``maxspeed`` column to numeric km/h (handles mph and units)."""
    raw = series.astype('string').str.lower()
    number = raw.str.extract(r'(\d+\.?\d*)')[0].astype('float')
    is_mph = raw.str.contains('mph', na=False)
    return np.where(is_mph, number * 1.60934, number)


def _edge_columns(r):
    """Return the set of column names on the ``edges`` table."""
    sql = (
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'edges'"
    )
    return set(r.get_df(sql)['column_name'])


def load_edges(r):
    """Load the routable edge attributes needed for LTS classification."""
    available = _edge_columns(r)
    # tag columns may be absent or use OSM colon names (cycleway:left); select defensively
    wanted = {
        'highway': 'highway',
        'oneway': 'oneway',
        'bicycle': 'bicycle',
        'foot': 'foot',
        'access': 'access',
        'motor_vehicle': 'motor_vehicle',
        'cycleway': 'cycleway',
        'cycleway:left': 'cycleway_left',
        'cycleway_left': 'cycleway_left',
        'cycleway:right': 'cycleway_right',
        'cycleway_right': 'cycleway_right',
        'maxspeed': 'maxspeed',
    }
    # osmid identifies the constituent OSM way(s) -- needed to look up per-way tags that
    # were not retained on the edges table (see load_bike_ramp)
    select = ['ogc_fid', '"from"', '"to"', 'length', 'osmid']
    for col, alias in wanted.items():
        if col in available:
            select.append(f'"{col}" AS {alias}')
    sql = f'SELECT {", ".join(select)} FROM edges'
    edges = r.get_df(sql)
    # guarantee the optional columns exist downstream
    for alias in [
        'highway', 'oneway', 'bicycle', 'foot', 'access', 'motor_vehicle',
        'cycleway', 'cycleway_left', 'cycleway_right', 'maxspeed',
    ]:
        if alias not in edges.columns:
            edges[alias] = pd.NA
    # warn if the OSM cycle tags never made it onto the edges table: cycle-
    # infrastructure classification then falls back to highway type only
    missing = [
        a
        for a in [
            'cycleway', 'cycleway_left', 'cycleway_right', 'bicycle',
            'motor_vehicle', 'foot',
        ]
        if a not in edges.columns or edges[a].isna().all()
    ]
    if missing:
        print(
            f'  WARNING: cycle tags absent/empty on edges ({", ".join(missing)}). '
            'bike_facility will fall back to highway type only. Rebuild the network '
            'with the cycling-2025 _03_create_network_resources, which retains the '
            'OSM cycle tags.',
        )
    return edges


def classify_cycleway(edges):
    """Assign a cycling-infrastructure class (R createCycleway -> bike_facility)."""
    foot = _lower(edges['foot'])
    bicycle = _lower(edges['bicycle'])
    motor = _lower(edges['motor_vehicle'])
    cw = _lower(edges['cycleway'])
    cwl = _lower(edges['cycleway_left'])
    cwr = _lower(edges['cycleway_right'])

    highway = edges['highway'].map(_pick_highway)

    foot_no = foot.isin(['no', 'restricted', 'private'])
    bike_yes = bicycle.str.contains(
        r'\b(?:yes|designated|official)\b', na=False,
    )
    motor_no = motor.isin(['no', 'private'])

    def _any(pattern):
        return (
            cw.str.contains(pattern, na=False)
            | cwl.str.contains(pattern, na=False)
            | cwr.str.contains(pattern, na=False)
        )

    cw_track = _any(r'\btrack\b')
    cw_lane = _any(r'\blane\b')
    cw_shared = _any(r'\bshared_lane\b')
    is_cycleway = highway == 'cycleway'

    # sequential precedence, mirroring the R if_else cascade
    hierarchy = np.where(is_cycleway, 4, 0)
    hierarchy = np.where(cw_shared & ~is_cycleway, 1, hierarchy)
    hierarchy = np.where(cw_lane & ~is_cycleway, 2, hierarchy)
    hierarchy = np.where(cw_track & ~is_cycleway, 3, hierarchy)
    hierarchy = np.where(foot_no & is_cycleway, 5, hierarchy)
    hierarchy = np.where(motor_no & bike_yes & (hierarchy < 5), 4, hierarchy)

    facility = pd.Series('no lane/track/path', index=edges.index)
    facility = facility.mask(hierarchy == 1, 'shared_street')
    facility = facility.mask(hierarchy == 2, 'simple_lane')
    facility = facility.mask(hierarchy == 3, 'separated_lane')
    facility = facility.mask(hierarchy == 4, 'shared_path')
    facility = facility.mask(hierarchy == 5, 'bikepath')
    return highway, facility


def assign_speed(edges, defaults=None):
    """Parse OSM maxspeed to km/h, filling gaps with per-highway defaults.

    Edges with neither a parsed speed nor a default are left NaN, which falls through
    to LTS 4 in assign_lts (matching the R behaviour; off-road classes are LTS 1
    regardless of speed).
    """
    defaults = defaults or DEFAULT_SPEED_KMH
    speed = pd.Series(parse_speed_kmh(edges['maxspeed']), index=edges.index)
    default_speed = edges['highway'].map(defaults)
    return speed.fillna(default_speed).round()


def assign_adt(highway, adt_by_highway=None):
    """Assumed ADT by road hierarchy (NaN for classes without an assumption).

    ``adt_by_highway`` (from ``load_adt_defaults``) maps highway class -> ADT; without
    it the built-in ``ADT_BY_GROUP`` assumption is used.
    """
    if adt_by_highway is not None:
        return highway.map(adt_by_highway).astype('float64')
    adt = pd.Series(np.nan, index=highway.index)
    adt = adt.mask(highway.isin(LOCAL), ADT_BY_GROUP['local'])
    adt = adt.mask(highway.isin(TERTIARY), ADT_BY_GROUP['tertiary'])
    adt = adt.mask(highway.isin(SECONDARY), ADT_BY_GROUP['secondary'])
    return adt


def motor_restricted(series):
    """Boolean mask of edges whose ``motor_vehicle`` tag bars general through-traffic.

    Handles list-like (``"['no', 'destination']"``) and ``;``-separated multi-values:
    an edge qualifies if *any* of its values is a restriction (see
    ``MOTOR_RESTRICTED_VALUES``).
    """
    raw = series.astype('string').str.lower()

    def _restricted(value):
        if value is None or pd.isna(value):
            return False
        tokens = (
            str(value)
            .replace('[', ' ').replace(']', ' ')
            .replace("'", ' ').replace('"', ' ')
            .replace(';', ',')
            .split(',')
        )
        return any(t.strip() in MOTOR_RESTRICTED_VALUES for t in tokens)

    return raw.map(_restricted).fillna(False).astype(bool)


def apply_motor_restriction(edges, speed, adt, local_adt=None):
    """Lower speed/ADT on motor-restricted (local-access-only) edges.

    Such edges carry little or no through motor traffic, so they behave as low-stress
    local streets: speed is capped at ``MOTOR_LOCAL_SPEED_KMH`` (also filling a missing
    speed) and ADT is set to the local floor -- ``local_adt``, by default the built-in
    ``ADT_BY_GROUP['local']`` (a region's ``traffic_volume`` ``local`` value where it
    sets one).  Returns ``(speed, adt)``.
    """
    local_adt = ADT_BY_GROUP['local'] if local_adt is None else float(local_adt)
    if 'motor_vehicle' not in edges.columns:
        return speed, adt
    mask = motor_restricted(edges['motor_vehicle']).to_numpy()
    if not mask.any():
        return speed, adt
    speed = speed.copy()
    adt = adt.copy()
    capped = np.minimum(speed.fillna(MOTOR_LOCAL_SPEED_KMH), MOTOR_LOCAL_SPEED_KMH)
    speed.loc[mask] = capped.loc[mask]
    local = pd.Series(local_adt, index=adt.index)
    adt.loc[mask] = np.minimum(adt.fillna(local_adt), local).loc[mask]
    print(f'  - motor_vehicle restriction (local access): {int(mask.sum())} edges')
    return speed, adt


def assign_region_adt(edges, adt_config=None):
    """The region's assumed ADT, with the motor-restriction adjustment applied.

    Combines ``load_adt_defaults`` (``cycling_indicators.traffic_volume``),
    ``assign_adt`` and ``apply_motor_restriction`` as ``compute_cycling_lts`` applies
    them, so diagnostics reproduce the pipeline.  Requires ``highway`` (resolved) and
    ``maxspeed_kmh`` on ``edges``.  Returns ``(maxspeed_kmh, adt, overrides)``, where
    ``overrides`` is empty when the region configured none.
    """
    adt_by_highway, overrides = load_adt_defaults(adt_config)
    adt = assign_adt(edges['highway'], adt_by_highway if overrides else None)
    # local-access-only edges (motor_vehicle=destination/private/no/...) behave as
    # low-stress local streets: cap speed and ADT before LTS classification
    speed, adt = apply_motor_restriction(
        edges, edges['maxspeed_kmh'], adt, local_adt=overrides.get('local'),
    )
    return speed, adt, overrides


def assign_lts(highway, facility, speed, adt, mixed_traffic_lts1_speed=None):
    """Assign LTS 1-4 (manuscript Table 1; R addLTS cascade, first match wins).

    ``mixed_traffic_lts1_speed`` is the speed at or below which a low-volume local
    street in mixed traffic is LTS 1; see ``MIXED_TRAFFIC_LTS1_SPEED``.
    """
    local_t_s = LOCAL + TERTIARY + SECONDARY
    lts1_speed = float(
        MIXED_TRAFFIC_LTS1_SPEED
        if mixed_traffic_lts1_speed is None
        else mixed_traffic_lts1_speed,
    )
    conditions = [
        # LTS 1 -- off-road paths
        facility.isin(['bikepath', 'shared_path']),
        highway.isin(OFFROAD),
        # LTS 1 -- separated cycle lanes
        (facility == 'separated_lane') & (speed <= 50),
        # LTS 1 -- on-road cycle lanes
        (facility == 'simple_lane') & highway.isin(local_t_s)
        & (adt <= 10000) & (speed <= 30),
        # LTS 1 -- mixed traffic
        highway.isin(LOCAL) & (adt <= 2000) & (speed <= lts1_speed),
        # LTS 2 -- separated cycle lanes
        (facility == 'separated_lane') & (speed <= 60),
        # LTS 2 -- on-road cycle lanes
        (facility == 'simple_lane') & highway.isin(local_t_s)
        & (adt <= 10000) & (speed <= 50),
        (facility == 'simple_lane')
        & (highway.isin(PRIMARY) | (highway.isin(local_t_s) & (adt > 10000)))
        & (speed <= 40),
        # LTS 2 -- mixed traffic
        highway.isin(LOCAL) & (adt <= 750) & (speed <= 50),
        highway.isin(LOCAL) & (adt <= 2000) & (speed <= 40),
        highway.isin(LOCAL + TERTIARY) & (adt <= 3000) & (speed <= 30),
        # LTS 3 -- on-road cycle lanes
        (facility == 'simple_lane') & (speed <= 60),
        # LTS 3 -- mixed traffic
        highway.isin(LOCAL) & (adt <= 750) & (speed <= 60),
        highway.isin(LOCAL + TERTIARY) & (adt <= 3000) & (speed <= 50),
        (
            highway.isin(SECONDARY + PRIMARY)
            | (highway.isin(LOCAL + TERTIARY) & (adt > 3000))
        )
        & (speed <= 40),
    ]
    choices = [1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3]
    return pd.Series(
        np.select(conditions, choices, default=4), index=highway.index,
    ).astype(int)


def _intersection_penalty(node_ids, buffer_a, node_max_lts, node_highway):
    """Unsignalised-intersection penalty (m) for approaching the given nodes.

    Mirrors the R formula ``(I_b - I_a) * (imped_b - 1)`` for the highest-LTS link
    'b' meeting at the node; signalised (and only signalised) nodes add nothing.
    Untagged / NA nodes count as unsignalised and receive the penalty.
    """
    max_lts = node_ids.map(node_max_lts)
    buffer_b = max_lts.map(LTS_BUFFER)
    imped_b = max_lts.map(LTS_IMPED)
    node_type = _lower(node_ids.map(node_highway))
    signalised = (
        (node_type == 'traffic_signals').fillna(False).to_numpy(dtype=bool)
    )
    penalty = np.where(signalised, 0.0, (buffer_b - buffer_a) * (imped_b - 1.0))
    return np.nan_to_num(np.asarray(penalty, dtype='float'), nan=0.0)


def add_impedance(
    r, edges, danger_weight=DANGER_WEIGHT, dismount_weight=DISMOUNT_WEIGHT,
):
    """LTS impedance and the two routing-cost columns used by cycling accessibility.

    Follows the manuscript (sections 2.2, 2.4) and the R reference ``length_weighted``.
    Two costs are produced:

    * ``cost_dist`` -- geometric distance for the *reachability* threshold (manuscript
      step 1).  Ridable links cost their geometric length; walkable dismount links
      (``foot_dismount``) cost ``length * dismount_weight`` (the walked distance, penalised
      for the slower speed of walking).  No stress terms -- this is a pure distance budget.
    * ``cost_lts`` / ``cost_lts_reverse`` -- the LTS-adjusted (danger-weighted) cost for the
      benefit-of-the-doubt indicator: geometric length x ``danger_weight`` on LTS 3-4
      ridable links, plus the LTS impedance; dismount links take ``length * dismount_weight``
      (they are LTS 1, so no danger term).

    ``lts_imped`` (manuscript section 2.2) has two components restored here: a link-based
    penalty ``length * (imped_a - 1)`` from the segment's own LTS (higher stress -> larger),
    plus an intersection penalty for entering a higher-stress unsignalised node.  The
    intersection term is directional (depends on the node entered), so the forward cost uses
    the 'to' node and the reverse cost the 'from' node.

    ``danger_weight`` (default 1.25) and ``dismount_weight`` (default 3.0) are configurable
    per region.  Requires ``bike_permitted`` and ``foot_dismount`` already set on ``edges``.
    """
    # node-level maximum LTS across all incident edges (the crossing link 'b')
    stacked = pd.concat(
        [
            edges[['from', 'lvl_traf_stress']].rename(columns={'from': 'node'}),
            edges[['to', 'lvl_traf_stress']].rename(columns={'to': 'node'}),
        ],
    )
    node_max_lts = stacked.groupby('node')['lvl_traf_stress'].max()
    node_highway = r.get_df('SELECT osmid, highway FROM nodes').set_index(
        'osmid',
    )['highway']

    buffer_a = edges['lvl_traf_stress'].map(LTS_BUFFER)
    to_penalty = _intersection_penalty(
        edges['to'], buffer_a, node_max_lts, node_highway,
    )
    from_penalty = _intersection_penalty(
        edges['from'], buffer_a, node_max_lts, node_highway,
    )
    length = edges['length'].to_numpy()
    dismount = edges['foot_dismount'].fillna(False).to_numpy(dtype=bool)

    # section 2.2 link-based impedance component: length * (imped_a - 1) by the link's own
    # LTS (0% at LTS 1, 5/10/15% at LTS 2/3/4).  Zero on dismount links (LTS 1).
    imped_a = edges['lvl_traf_stress'].map(LTS_IMPED).to_numpy(dtype='float')
    link_imped = length * (imped_a - 1.0)

    # cost_dist: pure geometric distance for the reachability threshold; walked dismount
    # links penalised by dismount_weight.  Symmetric (no directional intersection term).
    edges['cost_dist'] = np.where(dismount, length * dismount_weight, length)

    # cost_lts: danger-weighted (LTS 3-4 ridable x danger_weight) + LTS impedance;
    # dismount links take length * dismount_weight (LTS 1 -> no danger term).
    base_danger = np.where(
        edges['lvl_traf_stress'].isin([3, 4]).to_numpy(), danger_weight, 1.0,
    )
    weighted_length = np.where(
        dismount, length * dismount_weight, length * base_danger,
    )
    edges['lts_imped'] = link_imped + to_penalty
    edges['cost_lts'] = weighted_length + link_imped + to_penalty
    edges['cost_lts_reverse'] = weighted_length + link_imped + from_penalty
    # intersection penalty for *walking* the link, as charged on a footway (an LTS 1
    # link): used where a one-way street is walked against the flow (add_directed_costs)
    walk_buffer = pd.Series(LTS_BUFFER[1], index=edges.index)
    edges['walk_penalty'] = np.fmin(
        _intersection_penalty(
            edges['to'], walk_buffer, node_max_lts, node_highway,
        ),
        _intersection_penalty(
            edges['from'], walk_buffer, node_max_lts, node_highway,
        ),
    )
    return edges


def _columns(r, table):
    """Return the set of column names on a table (empty if it does not exist)."""
    sql = (
        'SELECT column_name FROM information_schema.columns '
        f"WHERE table_schema = 'public' AND table_name = '{table}'"
    )
    return set(r.get_df(sql)['column_name'])


def edge_is_oneway(oneway):
    """Boolean Series: is each edge's ``oneway`` value an unambiguous one-way?

    OSMnx stores a boolean.  A list value ("[False, True]", where ways of both kinds
    were merged) is not treated as one-way: which part is restricted is unknown, and
    OSMnx does not in practice merge across a change in ``oneway`` (the node between
    is an endpoint of the directed graph).
    """
    return _lower(oneway).isin(ONEWAY_TRUE).fillna(False).astype(bool)


def way_contraflow_cycling(ways):
    """Boolean Series: may a person ride against the flow of each one-way way?

    ``ways`` has one row per OSM way and the tag columns named in ``ONEWAY_TAG_KEYS``
    (absent columns are read as untagged).  True where the way carries any of the tags
    by which contraflow cycling is recorded; see ``ONEWAY_BICYCLE_NO`` and neighbours.
    A with-flow cycle lane on a one-way street (``cycleway:left=lane`` and nothing
    more) is deliberately not an exemption.
    """

    def _col(name):
        if name in ways:
            return _lower(ways[name])
        return pd.Series(pd.NA, index=ways.index, dtype='string')

    exempt = _col('oneway_bicycle').isin(ONEWAY_BICYCLE_NO)
    exempt |= _col('bicycle_backward').isin(BICYCLE_BACKWARD_YES)
    for key in CYCLEWAY_KEYS:
        exempt |= _col(key).str.startswith('opposite', na=False)
    for key in CYCLEWAY_ONEWAY_KEYS:
        exempt |= _col(key).isin(CYCLEWAY_CONTRAFLOW)
    return exempt.fillna(False).astype(bool)


def edge_contraflow_cycling(osmid, way_exempt):
    """Boolean Series: is contraflow cycling permitted along the *whole* of each edge?

    ``way_exempt`` maps OSM way id -> bool (``way_contraflow_cycling``).  An edge merged
    from several ways (a list-valued ``osmid``) is exempt only where every constituent
    way was found and is exempt: one un-exempted section still blocks the ride.
    """

    def _exempt(value):
        found = [way_exempt.get(w) for w in _way_ids(value)]
        return bool(found) and all(f is True for f in found)

    return osmid.map(_exempt).astype(bool)


def _oneway_direction_sql(line_table, has_oneway_from):
    """SQL giving, per one-way edge, whether its legal direction is "from" -> "to".

    Neither ``"from"``/``"to"`` nor ``u``/``v`` records the direction of travel: the
    network is stored undirected and ``"from"``/``"to"`` are assigned from the edge key
    (``_03_create_network_resources.create_pgrouting_network_topology``).  Three sources
    are used, in order of preference:

    1. ``oneway_from`` -- the node the legal direction starts at, recorded by ``_03``
       before the graph is made undirected (networks built from late 2026).
    2. The edge geometry, where it has more than two vertices.  OSMnx assembles the
       geometry of a simplified edge in the directed (legal) order, and it survives the
       undirected conversion (verified: 4,036 of 4,041 such edges, Las Palmas).
    3. The node order of the OSM way, for two-vertex edges.  An unsimplified edge has
       no stored geometry; one is drawn between its end nodes in whatever order the
       undirected graph lists them, so its orientation is arbitrary (half were against
       the legal direction).  The edge's end points are instead located along the way
       imported by osm2pgsql (``oneway=-1`` reverses it; on a closed way such as a
       roundabout the shorter way round is taken).

    ``resolved_by`` reports which applied ('recorded', 'geometry', 'way' or 'assumed').
    """
    is_oneway = (
        'lower(e.oneway::text) IN ('
        + ', '.join(f"'{v}'" for v in sorted(ONEWAY_TRUE))
        + ')'
    )
    recorded = 'e.oneway_from::bigint' if has_oneway_from else 'NULL::bigint'
    if line_table:
        way_join = f"""
        LEFT JOIN (
            SELECT DISTINCT ON (osm_id) osm_id, oneway AS tag, way
            FROM {line_table}
            WHERE highway IS NOT NULL AND GeometryType(way) = 'LINESTRING'
            ORDER BY osm_id, ST_Length(way) DESC
        ) l ON l.osm_id = e.way_id AND e.np = 2
        """
        way_cols = """
            l.tag,
            ST_IsClosed(l.way) AS closed,
            ST_LineLocatePoint(
                l.way, ST_Transform(ST_StartPoint(e.geom), ST_SRID(l.way))
            ) AS a,
            ST_LineLocatePoint(
                l.way, ST_Transform(ST_EndPoint(e.geom), ST_SRID(l.way))
            ) AS b
        """
    else:
        way_join = ''
        way_cols = (
            'NULL::text AS tag, NULL::boolean AS closed, '
            'NULL::float AS a, NULL::float AS b'
        )
    return f"""
    WITH e AS (
        SELECT e.ogc_fid, e."from", e.geom, ST_NPoints(e.geom) AS np,
               {recorded} AS oneway_from,
               CASE WHEN e.osmid::text ~ '^[0-9]+$'
                    THEN e.osmid::text::bigint END AS way_id,
               ST_Distance(ST_StartPoint(e.geom), n.geom)
                   <= ST_Distance(ST_EndPoint(e.geom), n.geom) AS from_at_start
        FROM edges e JOIN nodes n ON n.osmid = e."from"
        WHERE {is_oneway}
    ), w AS (
        SELECT e.ogc_fid, e."from", e.np, e.oneway_from, e.from_at_start, {way_cols}
        FROM e {way_join}
    ), d AS (
        SELECT *,
               CASE WHEN a IS NULL OR b IS NULL OR a = b THEN NULL
                    ELSE (
                        (a < b)
                        <> COALESCE(closed AND abs(a - b) > 0.5, false)
                    ) <> COALESCE(tag IN ('-1', 'reverse'), false)
               END AS geom_legal_by_way
        FROM w
    )
    SELECT ogc_fid,
           CASE WHEN oneway_from IS NOT NULL THEN oneway_from = "from"
                WHEN np > 2 THEN from_at_start
                WHEN geom_legal_by_way IS NOT NULL
                    THEN from_at_start = geom_legal_by_way
                ELSE from_at_start
           END AS fwd_from_to,
           CASE WHEN oneway_from IS NOT NULL THEN 'recorded'
                WHEN np > 2 THEN 'geometry'
                WHEN geom_legal_by_way IS NOT NULL THEN 'way'
                ELSE 'assumed'
           END AS resolved_by
    FROM d
    """


def load_bike_oneway(r, edges):
    """One-way streets as they apply to a person riding, and their legal direction.

    Returns ``(bike_oneway, bike_fwd_from_to)`` boolean Series aligned to ``edges``:

    * ``bike_oneway`` -- the edge is one-way (OSM ``oneway``, which OSMnx also sets for
      roundabouts) and contraflow cycling is not permitted along it
      (``way_contraflow_cycling``, read per way from the osm2pgsql hstore as
      ``load_bike_ramp`` does for staircase ramps).
    * ``bike_fwd_from_to`` -- the legal direction runs ``"from"`` -> ``"to"``
      (``_oneway_direction_sql``).  True, and meaningless, where not one-way.

    Whether the restriction actually constrains a route is decided later: a link that
    is walked anyway (``foot_dismount``) is not direction-restricted (see
    ``add_directed_costs``).
    """
    oneway = edge_is_oneway(edges['oneway'])
    fwd = pd.Series(True, index=edges.index)
    if not oneway.any():
        print('  - one-way streets: none tagged')
        return oneway, fwd
    line = f'{r.config["osm_prefix"]}_line'
    line_columns = _columns(r, line)
    if not line_columns:
        print(
            f'  - WARNING: {line} not found; contraflow cycling permissions '
            '(oneway:bicycle=no and similar) cannot be read, and the direction of '
            'two-vertex one-way edges without a recorded direction is assumed.',
        )
    direction = r.get_df(
        _oneway_direction_sql(
            line if line_columns else None,
            'oneway_from' in _edge_columns(r),
        ),
    ).set_index('ogc_fid')
    by_fid = edges['ogc_fid'].map(direction['fwd_from_to'])
    fwd = by_fid.where(by_fid.notna(), True).astype(bool)
    resolved = direction['resolved_by'].value_counts().to_dict()

    exempt = pd.Series(False, index=edges.index)
    if 'tags' in line_columns:
        select = ', '.join(
            f"tags->'{key}' AS {alias}"
            for key, alias in ONEWAY_TAG_KEYS.items()
        )
        ways = r.get_df(
            f'SELECT osm_id, {select} FROM {line} '
            f"WHERE highway IS NOT NULL AND tags ?| ARRAY["
            + ', '.join(f"'{key}'" for key in ONEWAY_TAG_KEYS)
            + ']',
        )
        if not ways.empty:
            way_exempt = dict(
                zip(
                    ways['osm_id'].astype('int64'),
                    way_contraflow_cycling(ways).tolist(),
                ),
            )
            exempt = edge_contraflow_cycling(edges['osmid'], way_exempt)
    bike_oneway = oneway & ~exempt
    print(
        f'  - one-way streets: {int(oneway.sum())} edges, of which '
        f'{int((oneway & exempt).sum())} permit contraflow cycling; direction from '
        f'{resolved}',
    )
    if resolved.get('assumed'):
        print(
            f"  - WARNING: the direction of {resolved['assumed']} one-way edges "
            'could not be established and is assumed to follow their geometry.',
        )
    return bike_oneway, fwd


def add_directed_costs(
    edges, contraflow=CONTRAFLOW_DEFAULT, dismount_weight=DISMOUNT_WEIGHT,
):
    """Directed traversal costs: riding a one-way street against the flow is not a route.

    Each edge keeps its single row and gains a cost for each direction of travel,
    ``*_ft`` for ``"from"`` -> ``"to"`` and ``*_tf`` for the reverse, in the
    cost / reverse_cost form pgRouting takes.  ``NO_ARC`` (-1) marks a direction that
    cannot be travelled.

    * ``cost_dist_ft`` / ``_tf`` -- the geometric cost (low-stress measures).
    * ``cost_lts_ft`` / ``_tf`` -- the stress penalty cost.
    * ``cost_ride_ft`` / ``_tf`` -- the geometric cost where the link can be *ridden*
      in that direction, else no arc (the ridden-throughout measure).

    Only the travel of a ridable link against a one-way restriction that applies to
    cyclists (``bike_oneway``) is affected; a ``foot_dismount`` link is walked, and
    walking is not direction-restricted.  With the flow, and on every two-way link, the
    costs are exactly the undirected ones -- ``cost_dist``, and the lesser of
    ``cost_lts`` and ``cost_lts_reverse``, which is what undirected routing has always
    charged -- so the one-way treatment is the only thing that changes.

    Against the flow, per ``contraflow`` (see ``CONTRAFLOW_MODES``):

    * ``dismount`` -- the bike is walked: ``length * dismount_weight``, plus (in the
      stress penalty cost) the intersection penalty of a walked, LTS 1 link.  As on a
      footway there is no danger term.  No arc in the ridden cost.
    * ``prohibit`` -- no arc in any cost.
    * ``permit`` -- as with the flow, so results match undirected routing exactly.

    Requires ``length``, ``cost_dist``, ``cost_lts``, ``cost_lts_reverse``,
    ``bike_permitted``, ``bike_oneway`` and ``bike_fwd_from_to``; ``walk_penalty``
    (``add_impedance``) is read as zero where absent.
    """
    if contraflow not in CONTRAFLOW_MODES:
        sys.exit(
            f"Unknown cycling_indicators.contraflow '{contraflow}' "
            f'(expected one of {list(CONTRAFLOW_MODES)}).',
        )
    length = edges['length'].to_numpy('float64')
    dist = edges['cost_dist'].to_numpy('float64')
    lts = np.fmin(
        edges['cost_lts'].to_numpy('float64'),
        edges['cost_lts_reverse'].to_numpy('float64'),
    )
    ridable = edges['bike_permitted'].fillna(False).to_numpy(dtype=bool)
    restricted = (
        edges['bike_oneway'].fillna(False).to_numpy(dtype=bool) & ridable
    )
    if contraflow == 'permit':
        restricted = np.zeros(len(edges), dtype=bool)
    fwd = edges['bike_fwd_from_to'].fillna(True).to_numpy(dtype=bool)
    # the direction of travel that runs against the flow, per edge
    against_ft = restricted & ~fwd
    against_tf = restricted & fwd

    if contraflow == 'dismount':
        walk_penalty = (
            edges['walk_penalty'].to_numpy('float64')
            if 'walk_penalty' in edges
            else 0.0
        )
        walked = length * dismount_weight
        against_dist, against_lts = walked, walked + walk_penalty
    else:
        against_dist = against_lts = np.full(len(edges), NO_ARC)

    edges['cost_dist_ft'] = np.where(against_ft, against_dist, dist)
    edges['cost_dist_tf'] = np.where(against_tf, against_dist, dist)
    edges['cost_lts_ft'] = np.where(against_ft, against_lts, lts)
    edges['cost_lts_tf'] = np.where(against_tf, against_lts, lts)
    edges['cost_ride_ft'] = np.where(against_ft, NO_ARC, dist)
    edges['cost_ride_tf'] = np.where(against_tf, NO_ARC, dist)
    return edges


def load_bike_ramp(r, edges):
    """Flag edges whose staircase sections carry a bicycle wheeling ramp.

    ``ramp:bicycle`` is not retained on the ``edges`` table, but ``_02_create_osm_resources``
    imports OSM with ``osm2pgsql --hstore``, so it is available per way in
    ``{osm_prefix}_line.tags``.  ``edges.osmid`` gives the constituent way id(s) -- a single
    id, or a list where OSMnx merged ways during simplification.

    An edge counts as ramped only if at least one of its ``highway=steps`` ways was found
    **and every one of them** has a positive ``ramp:bicycle`` (``BIKE_RAMP_VALUES``): a
    merged edge containing one un-ramped staircase is still impassable.  Edges with no
    matched steps way (including corridors, for which a ramp is meaningless) are False.
    """
    empty = pd.Series(False, index=edges.index)
    table = f'{r.config["osm_prefix"]}_line'
    if table not in r.tables:
        print(
            f'  - WARNING: {table} not found; cannot check ramp:bicycle, so no '
            'staircase will be exempted from the no_cycle ban.',
        )
        return empty
    ways = r.get_df(
        f"SELECT osm_id, tags->'ramp:bicycle' AS ramp FROM {table} "
        "WHERE highway = 'steps'",
    )
    if ways.empty:
        return empty
    ramped = dict(
        zip(
            ways['osm_id'].astype('int64'),
            _lower(ways['ramp']).isin(BIKE_RAMP_VALUES),
        ),
    )

    def _edge_ramped(osmid):
        found = [ramped[w] for w in _way_ids(osmid) if w in ramped]
        return bool(found) and all(found)

    flag = edges['osmid'].map(_edge_ramped).astype(bool)
    print(
        f'  - staircase edges exempted by ramp:bicycle: {int(flag.sum())} '
        f'(of {len(ramped)} steps ways checked)',
    )
    return flag


def _way_ids(value):
    """OSM way ids from an edge's ``osmid`` (a scalar, or a list where ways merged)."""
    ids = []
    for token in _tag_tokens(value):
        try:
            ids.append(int(token))
        except ValueError:
            continue
    return ids


def assign_bike_permitted(edges, no_cycle=None):
    """Flag edges where cycling is permitted.

    An explicit ``bicycle`` permission (``yes`` / ``designated`` / ``official``)
    **overrides** the ``no_cycle`` highway-class ban -- a footway or path signed for
    cycling (a German shared cycle/foot path is the common case) is bikeable even though
    its base class is on the no-cycle list.  A ``ramp:bicycle`` on the staircase overrides
    it too (``bike_ramp``, from ``load_bike_ramp``).  Cycling is barred only where
    ``bicycle`` is explicitly ``no`` / ``dismount`` / ``private``, or the *raw* highway tag
    contains a ``no_cycle`` class (see ``NO_CYCLE_DEFAULT``) with neither override.

    A ramp lifts only the *staircase* part of the ban.  Where a region bans riding on
    other classes too, those still bar it: a "['footway', 'steps']" way with a wheeling
    ramp in a region whose ``no_cycle`` includes ``footway`` is not ridable -- but it does
    become walkable (``compute_foot_dismount``), which is what the ramp actually buys.
    """
    no_cycle = no_cycle or NO_CYCLE_DEFAULT
    raw = _raw_highway(edges)
    bicycle = _lower(edges['bicycle'])
    bike_no = bicycle.isin(['no', 'dismount', 'private'])
    bike_yes = bicycle.str.contains(
        r'\b(?:yes|designated|official)\b', na=False,
    )
    # Non-staircase classes keep the original test against the *resolved* class, so this
    # change stays surgical.  (The same merged-tag blind spot exists for them -- a
    # "['footway', 'service']" way resolves to service and escapes a footway ban -- but
    # widening the test there would reclassify 456 further edges in Wuerzburg alone and is
    # a separate methodological decision.)
    other_banned = edges['highway'].isin(
        [c for c in no_cycle if c not in NO_DISMOUNT_HIGHWAYS],
    )
    steps_banned = (
        _has_class(raw, [c for c in no_cycle if c in NO_DISMOUNT_HIGHWAYS])
        & ~_bike_ramp(edges)
    )
    class_banned = (other_banned | steps_banned) & ~bike_yes
    return ~(bike_no | class_banned)


def _bike_ramp(edges):
    """The ``bike_ramp`` flag, defaulting to all-False when not supplied."""
    if 'bike_ramp' not in edges:
        return pd.Series(False, index=edges.index)
    return edges['bike_ramp'].fillna(False).astype(bool)


def compute_foot_dismount(edges):
    """Flag walkable-but-not-ridable ways the rider can dismount and walk along.

    A ``foot_dismount`` edge is a footway / path / pedestrian way (``DISMOUNT_HIGHWAYS``,
    all LTS 1) where cycling is **not** permitted but walking is -- i.e. not already
    ``bike_permitted`` and not barred to pedestrians (``foot`` / ``access`` not
    ``no`` / ``private``).  These are routable at a walked (dismount-weighted) cost so that
    sample points and destinations sitting on footways are not stranded; the walked
    distance is counted toward the accessibility threshold.  Unlike the earlier capped
    approach there is no distance limit here -- routing extent is bounded by the distance
    threshold and kept efficient by the banded accessibility routing.

    A way whose *raw* highway tag names a ``NO_DISMOUNT_HIGHWAYS`` class is excluded even
    when it also resolves to a dismount class ("['footway', 'steps']"), unless the
    staircase has a ``ramp:bicycle`` -- you cannot walk a bike up a staircase either.  Note
    this is deliberately not the region's ``no_cycle`` list, which bans *riding* and may
    well include the footways dismount exists to make walkable.
    """
    permitted = edges['bike_permitted'].fillna(False).to_numpy(dtype=bool)
    is_dismount_class = edges['highway'].isin(DISMOUNT_HIGHWAYS).to_numpy()
    class_banned = (
        _has_class(_raw_highway(edges), NO_DISMOUNT_HIGHWAYS) & ~_bike_ramp(edges)
    ).to_numpy()
    barred = _lower(edges['foot']).isin(['no', 'private']).to_numpy()
    if 'access' in edges.columns:
        barred = barred | _lower(edges['access']).isin(['no', 'private']).to_numpy()
    foot_dismount = pd.Series(
        (~permitted) & is_dismount_class & (~class_banned) & (~barred),
        index=edges.index,
    )
    print(
        f'  - foot dismount ways (walkable footway/path/pedestrian, not ridable): '
        f'{int(foot_dismount.sum())}',
    )
    return foot_dismount.fillna(False)


def write_back(r, edges):
    """Write the computed LTS columns back onto the edges table via a temp join."""
    out = edges[
        [
            'ogc_fid', 'bike_facility', 'maxspeed_kmh', 'adt',
            'lvl_traf_stress', 'lts_imped', 'cost_dist', 'cost_lts',
            'cost_lts_reverse', 'bike_permitted', 'foot_dismount',
            'bike_oneway', 'bike_fwd_from_to', *DIRECTED_COST_COLUMNS,
        ]
    ].copy()
    out.to_sql('_cycling_lts', r.engine, if_exists='replace', index=False)
    directed = [
        f'ALTER TABLE edges ADD COLUMN IF NOT EXISTS {column} double precision'
        for column in DIRECTED_COST_COLUMNS
    ]
    statements = [
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS bike_oneway boolean',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS bike_fwd_from_to boolean',
        *directed,
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS bike_facility text',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS maxspeed_kmh double precision',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS adt double precision',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS lvl_traf_stress integer',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS lts_imped double precision',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS cost_dist double precision',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS cost_lts double precision',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS cost_lts_reverse '
        'double precision',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS bike_permitted boolean',
        'ALTER TABLE edges ADD COLUMN IF NOT EXISTS foot_dismount boolean',
        """
        UPDATE edges e SET
            bike_facility = t.bike_facility,
            maxspeed_kmh = t.maxspeed_kmh,
            adt = t.adt,
            lvl_traf_stress = t.lvl_traf_stress,
            lts_imped = t.lts_imped,
            cost_dist = t.cost_dist,
            cost_lts = t.cost_lts,
            cost_lts_reverse = t.cost_lts_reverse,
            bike_permitted = t.bike_permitted,
            foot_dismount = t.foot_dismount,
            bike_oneway = t.bike_oneway,
            bike_fwd_from_to = t.bike_fwd_from_to,
            """
        + ', '.join(f'{c} = t.{c}' for c in DIRECTED_COST_COLUMNS)
        + """
        FROM _cycling_lts t WHERE e.ogc_fid = t.ogc_fid
        """,
        'CREATE INDEX IF NOT EXISTS edges_lvl_traf_stress_idx '
        'ON edges (lvl_traf_stress)',
        'DROP TABLE IF EXISTS _cycling_lts',
    ]
    with r.engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def compute_cycling_lts(r, config=None):
    """Classify LTS for all routable edges and write the results to the database."""
    config = config or {}
    speed_config = config.get('speed_limits', {})
    defaults = load_speed_defaults(speed_config)
    no_cycle = config.get('no_cycle', NO_CYCLE_DEFAULT)
    danger_weight = float(config.get('danger_weight', DANGER_WEIGHT))
    dismount_weight = float(config.get('dismount_weight', DISMOUNT_WEIGHT))
    lts_rules = config.get('lts_rules') or {}
    mixed_traffic_lts1_speed = float(
        lts_rules.get('mixed_traffic_lts1_speed', MIXED_TRAFFIC_LTS1_SPEED),
    )

    print('  - Loading routable edges...')
    edges = load_edges(r)
    print(f'  - Classifying LTS for {len(edges)} edges...')
    edges['bike_ramp'] = load_bike_ramp(r, edges)
    highway, facility = classify_cycleway(edges)
    # keep the raw (possibly list-valued) tag: the no_cycle ban is tested against every
    # token of it, not the single class it resolves to (see NO_CYCLE_DEFAULT)
    edges['highway_osm'] = edges['highway']
    edges['highway'] = highway
    edges['bike_facility'] = facility
    edges['maxspeed_kmh'] = assign_speed(edges, defaults)
    if speed_config.get('zones'):
        edges = apply_speed_zones(r, edges, speed_config['zones'])
    edges['maxspeed_kmh'], edges['adt'], adt_overrides = assign_region_adt(
        edges, config.get('traffic_volume'),
    )
    if adt_overrides:
        print(
            f'  - NOTE: assumed traffic volumes (ADT) overridden for this region: '
            f'{adt_overrides}; results are not directly comparable with regions '
            f'using the defaults {ADT_BY_GROUP}.',
        )
    if mixed_traffic_lts1_speed != MIXED_TRAFFIC_LTS1_SPEED:
        print(
            '  - NOTE: LTS 1 mixed-traffic speed threshold set to '
            f'{mixed_traffic_lts1_speed:g} km/h for this region (default '
            f'{MIXED_TRAFFIC_LTS1_SPEED:g}); results are not directly comparable '
            'with regions using the default.',
        )
    edges['lvl_traf_stress'] = assign_lts(
        edges['highway'], edges['bike_facility'],
        edges['maxspeed_kmh'], edges['adt'],
        mixed_traffic_lts1_speed=mixed_traffic_lts1_speed,
    )
    # off-road classes are LTS 1 irrespective of speed; only a *non*-off-road edge with
    # no speed is forced to LTS 4 by the missing value, so warn on exactly those
    forced_lts4 = (
        edges['maxspeed_kmh'].isna()
        & (edges['lvl_traf_stress'] == 4)
        & ~edges['highway'].isin(OFFROAD)
    )
    if int(forced_lts4.sum()):
        unknown = sorted(edges.loc[forced_lts4, 'highway'].dropna().unique())
        print(
            f'  - WARNING: {int(forced_lts4.sum())} non-off-road edges have no speed '
            f'and so default to LTS 4; classes without a default: {unknown}',
        )
    # bike_permitted and foot_dismount must precede add_impedance: walkable non-ridable
    # ways take the dismount weighting in the routing cost rather than being excluded
    edges['bike_permitted'] = assign_bike_permitted(edges, no_cycle)
    edges['foot_dismount'] = compute_foot_dismount(edges)
    edges = add_impedance(
        r, edges, danger_weight=danger_weight, dismount_weight=dismount_weight,
    )
    # one-way streets: directed costs, so that riding against the flow is not a route
    contraflow = str(config.get('contraflow', CONTRAFLOW_DEFAULT)).lower()
    edges['bike_oneway'], edges['bike_fwd_from_to'] = load_bike_oneway(r, edges)
    edges = add_directed_costs(
        edges, contraflow=contraflow, dismount_weight=dismount_weight,
    )
    restricted = edges['bike_oneway'] & edges['bike_permitted'].fillna(False)
    ridable_m = float(edges.loc[edges['bike_permitted'].fillna(False), 'length'].sum())
    print(
        f'  - contraflow treatment: {contraflow}; one-way for cyclists on '
        f'{int(restricted.sum())} ridable edges '
        f'({100 * float(edges.loc[restricted, "length"].sum()) / max(ridable_m, 1):.1f}% '
        'of ridable length)',
    )
    print('  - Writing LTS attributes back to edges...')
    write_back(r, edges)
    summary = (
        edges['lvl_traf_stress'].value_counts().sort_index().to_dict()
    )
    print(f'  - LTS edge counts (1-4): {summary}')


def cycling_lts_network(codename):
    start = time.time()
    script = '_cycling_lts_network'
    task = 'Classify cycling Level of Traffic Stress for the routable network'
    r = ghsci.Region(codename)
    config = cycling_config(r)
    if config is None:
        print(
            'cycling_indicators is not enabled for this region; '
            'skipping LTS network.',
        )
        return
    if 'edges' not in r.tables:
        sys.exit(
            'The edges table was not found; run _03_create_network_resources first.',
        )
    print('\nClassifying cycling Level of Traffic Stress...')
    compute_cycling_lts(r, config)
    script_running_log(r.config, script, task, start)
    r.engine.dispose()


def main():
    try:
        codename = sys.argv[1]
    except IndexError:
        codename = None
    cycling_lts_network(codename)


if __name__ == '__main__':
    main()
