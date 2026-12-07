"""
Global Healthy & Sustainable City Indicators.

A tool for calculating and reporting on spatial urban indicators to support research, planning and advocacy for healthy and sustainable cities.

Example usage to construct an r Region object containing the externally defined configuration for the study region corresponding to the codename, that may be used in further analyses as required:

import ghsci
codename = 'ES_Las_Palmas_2025'
r = ghsci.Region(codename)
"""

import os
import shutil
import sys
import time
import warnings

import adbc_driver_postgresql.dbapi as adbc_pg
import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import yaml
from geoalchemy2 import Geometry
from sqlalchemy import create_engine, inspect, text

warnings.filterwarnings(
    action='ignore',
    category=FutureWarning,
    message=r'.*The behavior of DataFrame concatenation with empty or all-NA entries is deprecated.*',
)


def get_env_var(var, env_path='/home/ghsci/.env'):
    if not os.path.exists(env_path):
        return None
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                if k.strip() == var:
                    return v.strip().strip('"').strip("'")
    return None


def configure(codename: str = None) -> None:
    """Initialise new study region configuration file."""
    sys.path.append('/home/ghsci/process')
    from configure import configuration as configure

    configure(codename)


def initialise_configuration():
    try:
        print(
            'Initialising project configuration files in the process/configuration folder...',
        )
        for folder, subfolders, files in os.walk('./configuration/templates'):
            for file in files:
                path_file = os.path.join(folder, file)
                if os.path.exists(f'./configuration/{file}'):
                    print(f'\t- {file} exists.')
                else:
                    shutil.copyfile(
                        path_file,
                        path_file.replace('templates/', ''),
                    )
                    print(f'\t- created {file}')
    except Exception as e:
        raise Exception(f'An error occurred: {e}')


def load_yaml(yml):
    """Load yaml file and return as dictionary."""
    if os.path.isfile(yml):
        with open(yml) as f:
            try:
                configuration = yaml.safe_load(f)
            except Exception as e:
                import subprocess as sp

                if hasattr(e, 'problem_mark'):
                    mark = e.problem_mark
                    yamllint_settings = (
                        '-d "{extends: relaxed, rules: {new-lines: disable}}"'
                    )
                    sp.call(f'yamllint {yml} {yamllint_settings}', shell=True)
                    sys.exit(
                        f"\nError parsing YAML file {yml.replace('/home/ghsci/', '')} at line {mark.line + 1}, column {mark.column + 1}.\n\nPlease review the above error and check the configuration file in a text editor and try again.  Incorrect indentation or spacing and mis-matched quotes may cause a failure to read a YAML configuration file and are worth checking for around the provided location of the error. Comparing with the example configuration file (ES_Las_Palmas_2025.yml) is recommended.\n\nAdditional advice is provided at https://github.com/healthysustainablecities/global-indicators/wiki/9.-Frequently-Asked-Questions-(FAQ)#configuration\n",
                    )
                else:
                    sys.exit(
                        f'\n\nError: {e}\n\nLoading of configuration file {yml} failed.  Please confirm that configuration has been completed for this city, consulting the provided example configuration files as required. Incorrect indentation or spacing and mis-matched quotes may cause a failure to read a YAML configuration file and are worth checking for. Comparing with the example configuration file (ES_Las_Palmas_2025.yml) is recommended.\n\nAdditional advice is provided at https://github.com/healthysustainablecities/global-indicators/wiki/9.-Frequently-Asked-Questions-(FAQ)#configuration.\n\nFor more details, enter:\nconfigure\n\nFurther assistance may be requested by logging an issue at:\nhttps://github.com/global-healthy-liveable-cities/global-indicators/issues\n\n',
                    )
        if isinstance(configuration, dict) and 'description' in configuration:
            # remove description from yaml, if present
            configuration.pop('description', None)
        return configuration
    elif os.path.splitext(os.path.basename(yml))[0] == 'None':
        sys.exit(
            'This script requires the code name of a configured study region '
            'be provided as an argument:\n\n'
            'configure <codename>\n'
            'analysis <codename>\n'
            'generate <codename>\n'
            'compare <reference> <comparison>\n\n'
            'Alternatively, each of the above commands can be run without a codename to view usage instructions.\n\n'
            'Each of the steps (configure, analysis, generate, compare) needs to be successfully completed before moving to the next.\n\n'
            'The provided example for Las Palmas de Gran Canaria, Spain, may be run by using the codename: ES_Las_Palmas_2025\n\n'
            f'The code names for all currently configured regions are {region_names}\n',
        )
    else:
        codename = os.path.basename(yml).replace('.yml', '')
        initialise = input(
            f'\nThe configuration file {yml} could not be located.\nDo you want to initialise a new study region, {codename}?\nEnter "1" for yes, or any other value to skip.\n',
        )
        if initialise == '1':
            configure(codename)
            return None
        else:
            print(
                'For more details, see:\nhttps://github.com/healthysustainablecities/global-indicators/wiki/5.-Detailed-Setup#configuration\n\n',
            )
            return None


def load_yaml_with_template_defaults(file) -> dict:
    """Load a project configuration file, restoring any definitions added to its shipped template since the local copy was made.

    The process/configuration folder is created once, by copying the templates,
    and is thereafter the user's own: it is not tracked, and initialise_configuration
    deliberately leaves an existing file alone so that local settings survive an
    upgrade.  The consequence is that a definition *added* to a template by an
    upgrade is absent from every configuration folder created before it, which
    would otherwise surface as a KeyError partway through an analysis rather
    than as anything the user could act on.

    Definitions the local copy does have are left exactly as they are, including
    where they have been edited; only missing top-level definitions are filled in
    from the template.  Where no template is available the configuration is
    returned unchanged.
    """
    import copy

    configuration = load_yaml(f'{config_path}/{file}')
    template_path = f'{config_path}/templates/{file}'
    if not isinstance(configuration, dict) or not os.path.isfile(
        template_path,
    ):
        return configuration
    template = load_yaml(template_path)
    if not isinstance(template, dict):
        return configuration
    missing = [key for key in template if key not in configuration]
    if missing:
        print(
            f'\nThe following definitions have been added to the {file} '
            'configuration template since the copy in your process/configuration '
            f'folder was created: {", ".join(missing)}.\nTheir default definitions '
            'have been loaded for this session.  To record them in your own '
            'configuration (recommended, so that they can be reviewed and '
            f'tuned), copy them from process/configuration/templates/{file}.\n',
        )
        for key in missing:
            configuration[key] = copy.deepcopy(template[key])
    return configuration


def _configured_resolution(resolution):
    """Read a configured raster resolution as an (x, y) cell size.

    Raster population sources record their resolution in the region
    configuration as 'population: resolution', conventionally a value in
    metres written with a trailing unit, e.g. '100m' or '1000m'.

    Returns a tuple in the units of the project coordinate reference
    system, for use as the 'resolution' argument when reprojecting.
    Returns None when the configured value is not a resolution in
    metres -- vector population sources record a descriptive value there
    instead, such as 'AGEB', and geographic raster sources record an
    angular resolution, such as '9 arcsec' -- in which case
    reprojection falls back to preserving the source pixel count.
    """
    if resolution is None:
        return None
    if isinstance(resolution, (int, float)) and not isinstance(
        resolution,
        bool,
    ):
        size = float(resolution)
    else:
        value = str(resolution).strip().lower().removesuffix('m').strip()
        try:
            size = float(value)
        except ValueError:
            return None
    return (size, size) if size > 0 else None


# Endpoint against which Earth Engine refreshes its credentials.  It is
# only reached to establish, quickly, whether authentication is possible
# before initialising Earth Engine, which retries at length without a
# timeout of its own.
EE_AUTHENTICATION_HOST = 'oauth2.googleapis.com'


# Codenames that have been superseded, along with the advice to offer
# for the study region that replaced them.  A retired codename is no
# longer maintained, but where its configuration file is still present it
# is still loaded: results analysed under it remain usable, for example
# to compare them with those of its replacement.
_retired_example = (
    "\nThe example study region '{codename}' has been superseded by "
    "'ES_Las_Palmas_2025', which uses more recent data and keeps its "
    'configuration alongside its data, in '
    'process/data/examples/ES_Las_Palmas_2025.\n\n'
    'Load the current example with any of:\n'
    '  r = ghsci.example()\n'
    "  r = ghsci.example('ee')   # the Earth Engine variant\n"
    "  r = ghsci.Region('ES_Las_Palmas_2025')\n"
    "  r = ghsci.Region('data/examples/ES_Las_Palmas_2025')   # by path\n"
)
RETIRED_CODENAMES = {
    codename: _retired_example.format(codename=codename)
    for codename in [
        'example_ES_Las_Palmas_2023',
        'example_ES_Las_Palmas_2023-ee',
    ]
}


def retired_codename_notice(codename: str, yaml_path: str) -> str:
    """Return advice for a retired codename, given whether it resolves."""
    notice = RETIRED_CODENAMES[codename]
    if os.path.isfile(yaml_path):
        located = yaml_path.replace(f'{folder_path}/', '')
        return notice + (
            f'\nThe configuration found at {located} is no longer '
            'maintained, but will still be loaded: results already analysed '
            'under this codename remain usable, for example to compare them '
            'with those of the current example.\n'
        )
    return notice + '\nNo configuration file was found for this codename.\n'


def custom_data_entries(category_config):
    """Normalise a points_of_interest / areas_of_interest category to a list of data entries.

    A category (e.g. 'pt_any', or 'public_open_space') may be configured as:

    - a mapping with a category-level 'replace' setting and a 'data_sources'
      list of data entries (the preferred form for multiple data sources
      pooled within the one category);
    - a bare list of data entries (per-entry 'replace' settings must agree);
    - a single data entry mapping.

    Each data entry has a 'data' path and optional metadata (source,
    publication_date, url, licence, citation).  Entries lacking 'data' are
    omitted.  'replace' relates to the category as a whole: it determines
    whether the pooled custom data replace the OpenStreetMap derivation for
    that category (custom data sources never replace one another); with the
    category-level form it is inherited by each entry, and any entry-level
    setting that contradicts it is reported by custom_data_replace.
    """
    if (
        isinstance(category_config, dict)
        and isinstance(category_config.get('data_sources'), list)
        and category_config.get('data') is None
    ):
        replace = bool(category_config.get('replace', False))
        entries = [
            entry
            for entry in category_config['data_sources']
            if isinstance(entry, dict) and entry.get('data') is not None
        ]
        for entry in entries:
            if 'replace' in entry and bool(entry['replace']) != replace:
                raise ValueError(
                    "An entry-level 'replace' setting contradicts its "
                    "category-level 'replace' setting: 'replace' relates to "
                    'the category as a whole (whether the pooled custom data '
                    'replace the OpenStreetMap derivation), so set it once at '
                    f'the category level. Entry: {entry.get("data")}',
                )
            # inherit the category-level replace setting
            entry.setdefault('replace', replace)
        return entries
    if isinstance(category_config, dict):
        category_config = [category_config]
    if not isinstance(category_config, list):
        return []
    return [
        entry
        for entry in category_config
        if isinstance(entry, dict) and entry.get('data') is not None
    ]


def osm_open_space_config(config) -> dict:
    r"""Return the OpenStreetMap open space tag definitions to use for a region.

    Returns a deep copy of the global ``osm_open_space`` configuration
    (``configuration/osm_open_space.yml``) with any region-specific overrides
    applied and the derived criteria (used directly by the open space setup
    queries) resolved.  Because it is a copy, region overrides never leak into
    other regions analysed in the same session.

    A region may optionally override individual open space definitions via an
    ``osm_open_space`` entry within its ``areas_of_interest`` configuration --
    a sibling of, and distinct from, the custom ``public_open_space`` data
    entry -- so that locally-relevant open space typologies can be captured
    without pre-processing custom data.  Any key **not** provided keeps its
    global default; a key that **is** provided directly replaces that
    definition's ``criteria``, so the definition in use is explicit in the
    region configuration.  The intended workflow is to copy the relevant
    ``criteria`` from the global configuration and edit it, e.g. to count
    urban forests (``natural=wood``) as public open space::

        areas_of_interest:
          osm_open_space:
            os_inclusion: "p.leisure IS NOT NULL OR ... OR p.\"natural\" IN ('wood')"

    The value may be given directly as the replacement ``criteria`` (a string,
    or a list for list-valued definitions such as ``os_required``), or as a
    mapping containing a ``criteria`` key, so that a whole block may be copied
    from the global configuration and edited in place.

    Note that overriding a definition opts that region out of subsequent
    improvements to the global default, and that results are not directly
    comparable with regions using the defaults -- record any override in the
    region's validation provenance.  Derived criteria (``public_space``,
    ``exclusion_criteria``) are always recomposed from their source
    definitions and so cannot be overridden directly.
    """
    import copy

    oss = copy.deepcopy(osm_open_space)
    overrides = {}
    areas_of_interest = (config or {}).get('areas_of_interest')
    if isinstance(areas_of_interest, dict):
        configured = areas_of_interest.get('osm_open_space')
        if isinstance(configured, dict):
            overrides = configured
    for key, value in overrides.items():
        if key not in oss:
            raise ValueError(
                f"Unknown osm_open_space definition '{key}' configured for this "
                'region (areas_of_interest: osm_open_space). Valid definitions '
                f'are: {", ".join(sorted(oss))}.',
            )
        if isinstance(value, dict):
            if 'criteria' not in value:
                raise ValueError(
                    f"The osm_open_space override for '{key}' is a mapping "
                    "without a 'criteria' key; provide the replacement criteria "
                    'directly, or as a mapping containing a criteria key.',
                )
            oss[key].update(value)
        else:
            oss[key]['criteria'] = value
    # resolve the derived criteria used directly by the open space setup queries
    oss['exclusion_criteria'] = (
        f"{oss['os_excluded_keys']['criteria']} OR {oss['os_excluded_values']['criteria']}"
    )
    oss['exclude_tags_like_name'] = (
        """(SELECT array_agg(tags) from (SELECT DISTINCT(skeys(tags)) tags FROM open_space) t WHERE tags ILIKE '%name%')"""
    )
    oss['public_space'] = (
        f"{oss['public_not_in']['criteria']} AND {oss['additional_public_criteria']['criteria']}".replace(
            ',)',
            ')',
        )
    )
    return oss


def custom_data_replace(entries, context='') -> bool:
    """Return the shared 'replace' setting for a category's custom data entries.

    Multiple data sources may be configured for a category, but they must
    agree on whether they collectively replace the OpenStreetMap derivation
    for that category ('replace: true' for every entry) or supplement it
    (the default).  A mixed configuration raises ValueError.
    """
    replace = {bool(entry.get('replace', False)) for entry in entries}
    if len(replace) > 1:
        raise ValueError(
            f"Mixed 'replace' settings configured for custom data ({context}): "
            'all data entries for a category must either replace OpenStreetMap '
            '(replace: true for every entry) or supplement it (the default).',
        )
    return replace.pop() if replace else False


def _resolve_custom_data_paths(section) -> None:
    """Resolve the data paths of a custom data section in place.

    Applies to the 'points_of_interest' and 'areas_of_interest' sections,
    whose categories may each be configured as a single data entry, a bare
    list of entries, or a mapping carrying a category-level 'replace' setting
    and a 'data_sources' list.  Only the first of those forms was previously
    resolved, so the others were passed to ogr2ogr as configured -- relative
    to the project data directory, and so not found from the working
    directory the analysis runs in.

    custom_data_entries returns the configured entry mappings themselves
    rather than copies, so writing the resolved path back to an entry updates
    the configuration.  A path that already begins with the project data
    directory is left alone, so that resolution is idempotent.
    """
    if not isinstance(section, dict):
        return
    for category in section.values():
        for entry in custom_data_entries(category):
            data = entry.get('data')
            if isinstance(data, str) and not data.startswith(f'{data_path}/'):
                entry['data'] = f'{data_path}/{data}'


def _normalise_data_key(data_dictionary, region, data):
    """Accept 'data_dir' as a deprecated synonym for the 'data' path key.

    The path to a dataset is configured as 'data', consistent with the
    'study_region_boundary' and 'custom_aggregations' sections.  Earlier
    versions used 'data_dir' for the 'population', 'urban_region' and
    'OpenStreetMap' sections, and existing region configuration files and
    datasets.yml entries using that key are still read.  Normalising here,
    where both region-inline and datasets.yml definitions are resolved,
    means the rest of the software only ever sees 'data'.
    """
    if 'data_dir' not in data_dictionary:
        return data_dictionary
    deprecated = data_dictionary.pop('data_dir')
    if 'data' in data_dictionary and data_dictionary['data'] != deprecated:
        sys.exit(
            f'\n{region}.yml error: The {data} configuration defines '
            f"both 'data' ('{data_dictionary['data']}') and the "
            f"deprecated synonym 'data_dir' ('{deprecated}') with "
            "different values.  Please remove 'data_dir' and configure "
            "the required path using 'data' alone.\n",
        )
    if 'data' not in data_dictionary:
        data_dictionary['data'] = deprecated
    return data_dictionary


# Built-in fallback defaults for GTFS transit analysis, used when neither
# the study region's own 'gtfs_feeds' configuration nor a project-wide
# 'gtfs' block (in config.yml, or a legacy user datasets.yml) specifies a
# value.  route_type codes follow https://gtfs.org/schedule/reference/
GTFS_DEFAULTS = {
    'headway': 'pt_stops_headway',
    'data_dir': 'transit_feeds',
    'analysis_period': ['07:00:00', '19:00:00'],
    'default_modes': {
        'Tram': {'route_types': [0], 'agency_id': None},
        'Metro': {'route_types': [1], 'agency_id': None},
        'Rail': {'route_types': [2], 'agency_id': None},
        'Bus': {'route_types': [3], 'agency_id': None},
        'Ferry': {'route_types': [4], 'agency_id': None},
        'Cable tram': {'route_types': [5], 'agency_id': None},
        'Aerial lift': {'route_types': [6], 'agency_id': None},
        'Funicular': {'route_types': [7], 'agency_id': None},
        'Trolleybus': {'route_types': [11], 'agency_id': None},
        'Monorail': {'route_types': [12], 'agency_id': None},
    },
}


def resolve_gtfs_setting(key, *region_scopes):
    """Resolve a GTFS analysis setting from the most specific scope available.

    Study region scopes passed in region_scopes (e.g. an individual feed's
    configuration, then the region's 'gtfs_feeds' block) take precedence,
    followed by a legacy 'gtfs' block in an optional user datasets.yml,
    then the project-wide 'gtfs' block in config.yml, and finally the
    built-in GTFS_DEFAULTS.
    """
    sources = [s for s in region_scopes if isinstance(s, dict)] + [
        datasets.get('gtfs') or {},
        settings.get('gtfs') or {},
    ]
    for source in sources:
        value = source.get(key)
        if value not in (None, '', 'null'):
            return value
    return GTFS_DEFAULTS[key]


def get_gtfs_folder_path(folder) -> str:
    """Resolve the folder holding a study region's GTFS feeds.

    The configured 'folder' is a path relative to the project data
    directory, like every other configured data path, so that a feed can
    be stored alongside the other data for its study region.  Earlier
    versions resolved it relative to a shared GTFS root instead (by
    default 'transit_feeds'), so a folder that is not found in the project
    data directory is also looked for there.  Where neither exists the
    project data directory location is returned, so that reported errors
    name the expected location.
    """
    data_root = f'{folder_path}/process/data'
    configured = f'{data_root}/{folder}'
    if os.path.exists(configured):
        return configured
    gtfs_root = resolve_gtfs_setting('data_dir')
    legacy = f'{data_root}/{gtfs_root}/{folder}'
    if os.path.exists(legacy):
        return legacy
    return configured


def _warn_deprecated_parameters(r, codename) -> None:
    """Advise on deprecated study region configuration parameters.

    An urban region is an ordinary spatial dataset, and the software
    should not require it to be the Global Human Settlement Layer.  A
    subset is selected using a '-where' query on the configured 'data'
    path, as for any other dataset.  The 'urban_query' and
    'covariate_data' parameters, and the linkage of covariates from the
    GHSL Urban Centre Database, predate that and are deprecated.  The
    OpenStreetMap query used to retrieve the routable network was
    likewise named for the pedestrian network it usually describes,
    rather than for what it is.  All are still honoured so that
    existing configurations keep working.
    """
    urban_region = r.get('urban_region') or {}
    if not isinstance(urban_region, dict):
        urban_region = {}
    network = r.get('network') or {}
    if not isinstance(network, dict):
        network = {}
    advice = []
    if r.get('urban_query') is not None:
        advice.append(
            "  'urban_query' is deprecated.  Select the urban region by "
            "appending a '-where' query to the 'data' path configured "
            'under \'urban_region\', for example:\n'
            '    data: path/to/urban_centres.gpkg:layer_name -where '
            '"name=\'Your city\'"',
        )
    if r.get('covariate_data') is not None:
        advice.append(
            "  'covariate_data' is deprecated.  Linking covariates from "
            'an urban region dataset is not core functionality of this '
            'software; where such attributes are wanted, join them to '
            'the generated outputs using pandas, QGIS or similar.',
        )
    if urban_region.get('covariates') is not None:
        advice.append(
            "  The 'covariates' list under 'urban_region' is deprecated, "
            "for the reason given for 'covariate_data'.",
        )
    for deprecated in ('network', 'pedestrian'):
        if network.get(deprecated) is not None:
            advice.append(
                f"  '{deprecated}' in the 'network' section is deprecated, "
                "and has been read as 'openstreetmap_query'.  Please rename "
                'it: the query may describe a network for any mode of '
                'active travel, not only walking.',
            )
    if advice:
        print(
            f'\nDeprecation notice for {codename}:\n'
            + '\n'.join(advice)
            + '\n\nThese parameters continue to be supported, however they '
            'are no longer demonstrated in the example configuration and '
            'may be removed in a future release.\n',
        )


def custom_sample_points_only_caution(codename) -> str:
    """Caution on what analysing custom sample points only implies.

    With 'sampling: custom_sample_points_only', the custom points are the
    only sample points.  Values at each point are unaffected, but measures
    standardised against, or summarised over, all sample points assume
    that the sample points cover the region's residential areas, as those
    generated along the network do.  That holds for a complete set of
    residential address points, but not for a partial set such as the
    addresses of study participants.
    """
    return (
        f'\nCaution: {codename} is configured to analyse its custom sample '
        "points only ('custom_sample_points_only').  Indicators estimated at "
        'each point (access to and distance from destinations, population '
        'and intersection density, linked indicators) are unaffected.  '
        'Measures standardised against, or summarised over, all sample '
        "points assume that the custom points cover the region's residential "
        'areas, as the sample points otherwise generated along the network '
        'do.  They may be representative if the custom points are, for '
        'example, a complete set of residential address points, but may not '
        'be accurate for a partial set, such as the addresses of study '
        'participants:\n'
        '  - Walkability (and any walkability variants) is standardised '
        'against the custom points, so it describes each point relative to '
        'the others analysed, rather than to the region as a whole.\n'
        '  - Grid summaries include only cells containing a custom point, '
        'each the mean of its points, and region summaries average those '
        'cells, weighted by their whole population (pop_ measures) or '
        'equally (unweighted measures).  Where the custom points do not '
        'cover the region, these are neither estimates for the region nor '
        'averages of the custom points (for which, take the mean of the '
        'sample point indicators directly), and should not be reported as '
        'either.\n'
        '  - Cycling dismount priority credits each point with an equal share '
        "of its grid cell's population, so a lone custom point carries the "
        "whole cell's population.\n"
        '  - In a series, timepoints whose custom points fall in different '
        'grid cells will not align on the grid; compare them by custom '
        'point or custom aggregation instead.\n'
        'Where the custom points do not cover the region, also analyse it '
        'without this option for results representing the region as a '
        'whole.\n'
    )


def _is_pipeline_step() -> bool:
    """Whether running as one of the analysis pipeline's step scripts.

    Each step (e.g. _07_locate_origins_destinations.py) loads the region
    afresh in its own process, so notices printed whenever a region loads
    would otherwise repeat for every step in the processing log.
    """
    script = os.path.basename(sys.argv[0]) if sys.argv else ''
    return script.startswith('_') and script.endswith('.py')


def _resolve_openstreetmap_query(network_config):
    """Resolve the OSMnx custom filter query used to retrieve a network.

    Study region configuration takes precedence over the project-wide
    default configured under 'network_analysis' in config.yml.  In both
    scopes, 'network' and 'pedestrian' are honoured as deprecated
    aliases of 'openstreetmap_query', and a single item list is
    accepted as well as a string.
    """
    for source in (network_config, settings['network_analysis']):
        for key in ('openstreetmap_query', 'network', 'pedestrian'):
            query = source.get(key)
            if query is not None:
                return query[-1] if isinstance(query, list) else query
    sys.exit(
        'No OpenStreetMap query has been configured for retrieving the '
        "routable network.  Please define 'openstreetmap_query' under "
        "'network_analysis' in configuration/config.yml, or under "
        "'network' in the study region configuration file.",
    )


REGION_CONFIG_MARKER = 'study_region_boundary:'


def _looks_like_region_config(path: str) -> bool:
    """Check whether a YAML file declares a study region boundary.

    Configuration files kept directly in the data folder sit alongside
    other YAML files that do not describe a study region (a longitudinal
    series, for example).  A study region configuration is identified by
    the presence of the required top-level parameter
    'study_region_boundary', tested by scanning the file rather than
    parsing it.
    """
    try:
        with open(path, encoding='utf-8') as file:
            return any(line.startswith(REGION_CONFIG_MARKER) for line in file)
    except (OSError, UnicodeDecodeError):
        return False


def get_region_configs() -> dict:
    """Locate the configuration file for each configured study region.

    A study region's configuration is kept with the data it describes,
    under process/data: either in a 'configuration' folder within the
    region's own data folder (for example,
    process/data/examples/ES_Las_Palmas_2025/configuration; this is the
    recommended pattern, and what 'configure <codename>' creates, as it
    makes that folder a complete and portable description of the study
    region), or directly in the data folder (for example,
    process/data/MX/MX_Mexicali_2025.yml).  Configuration files in the
    project configuration folder (process/configuration/regions) are
    also read, for study regions that were set up there.

    Returns a dictionary of codenames and the path to the configuration
    file defining each.  Where more than one file defines the same
    codename, every path is recorded so that loading it can report the
    ambiguity rather than silently choosing one.
    """
    import glob

    def excluded(path: str) -> bool:
        """Exclude folders prefixed with an underscore.

        These are used for outputs and archives (for example,
        _study_region_outputs), not for study region data.
        """
        relative = path.replace(os.sep, '/').replace(f'{data_path}/', '')
        return any(x.startswith('_') for x in relative.split('/')[:-1])

    candidates = sorted(glob.glob(f'{config_path}/regions/*.yml'))
    # Co-located configurations, at one and two levels below the project
    # data directory, covering both 'AU_Woy_Woy_2025/configuration' and
    # 'examples/ES_Las_Palmas_2025/configuration'.  The globs are bounded
    # rather than recursive: the data directory holds large datasets, and
    # in some deployments cloud-backed storage, so it is not walked.
    for depth in ['*', '*/*']:
        candidates += sorted(
            x
            for x in glob.glob(f'{data_path}/{depth}/configuration/*.yml')
            if not excluded(x)
        )
    # Configurations kept directly in the data folder, at one and two
    # levels (for example, 'data/US_Los_Angeles.yml' and
    # 'data/MX/MX_Mexicali_2025.yml').  Unlike a 'configuration' folder,
    # these locations also hold YAML files that do not describe a study
    # region, so each candidate is checked for the marker of one.
    for depth in ['', '*/']:
        candidates += sorted(
            x
            for x in glob.glob(f'{data_path}/{depth}*.yml')
            if not excluded(x) and _looks_like_region_config(x)
        )
    configs = {}
    for path in candidates:
        codename = os.path.splitext(os.path.basename(path))[0]
        configs.setdefault(codename, []).append(path.replace(os.sep, '/'))
    return configs


# get names of regions for which configuration files exist
def get_region_names() -> list:
    return sorted(get_region_configs())


def get_region_config_path(codename) -> str:
    """Return the path of the configuration file for a codename.

    Where a codename is not yet configured, the path at which
    'configure <codename>' would create its configuration is returned.

    Exits with advice where a codename is defined more than once, since
    the regions would otherwise share an output folder and database.
    """
    paths = get_region_configs().get(codename, [])
    if len(paths) > 1:
        listed = '\n  '.join(x.replace(f'{folder_path}/', '') for x in paths)
        sys.exit(
            f"\nThe study region codename '{codename}' is defined by more "
            f'than one configuration file:\n  {listed}\n\nA codename '
            'identifies a study region throughout analysis, including its '
            'output folder and database, so it must be unique.  Please '
            'rename or remove one of the above files, or load the intended '
            'one using its path, for example:\n'
            f"  r = ghsci.Region('{paths[0].split('/process/')[-1]}')\n",
        )
    if paths:
        return paths[0]
    return f'{data_path}/{codename}/configuration/{codename}.yml'


# Series variants: a study region configuration may define a 'series' of
# timepoints (or sensitivity analysis scenarios), each overriding a subset
# of its parameters.  A variant is identified by the codename
# '{base codename}_{timepoint key}', and is recorded in its configuration
# (config['yaml']) as '{base configuration path}::{timepoint key}', from
# which each analysis subprocess reconstructs the identical variant.
SERIES_VARIANT_SEPARATOR = '::'


def merge_overrides(base: dict, overrides: dict) -> dict:
    """Return a copy of a configuration with overrides merged in.

    Dictionaries are merged recursively, so an override need only name the
    parameters it changes; other values (including lists) replace what they
    override.  An override of null removes a parameter.  A dictionary
    including '_replace: true' replaces the corresponding block outright
    rather than being merged into it, as is required where the keys
    themselves vary (e.g. the feed paths of 'gtfs_feeds', which would
    otherwise accumulate).
    """
    import copy

    merged = copy.deepcopy(base) if isinstance(base, dict) else {}
    for key, value in (overrides or {}).items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, dict):
            value = dict(value)
            replace = value.pop('_replace', False) is True
            if replace or not isinstance(merged.get(key), dict):
                merged[key] = merge_overrides({}, value)
            else:
                merged[key] = merge_overrides(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def get_series_timepoints(config: dict) -> dict:
    """Return the series timepoints of a region configuration, keyed by string.

    YAML reads an unquoted key such as 2016 as a number, so keys are
    normalised to strings (as used in variant codenames).
    """
    if not isinstance(config, dict):
        return {}
    series = config.get('series') or {}
    timepoints = series.get('timepoints') or {}
    return {str(key): (spec or {}) for key, spec in timepoints.items()}


def series_variant_codename(base_codename: str, key: str) -> str:
    """Return the codename of a series variant."""
    return f'{base_codename}_{key}'


def _read_yaml_quietly(path):
    """Read a YAML file, returning None rather than exiting on failure."""
    try:
        with open(path, encoding='utf-8') as f:
            return yaml.safe_load(f)
    except Exception:
        return None


def resolve_series_variant(name):
    """Resolve a series variant name to its base configuration.

    Accepts '{configuration path or codename}::{timepoint key}', or a bare
    variant codename '{base codename}_{timepoint key}' that does not itself
    name a configuration file, in which case splits at underscores are
    tried from the right until a configured region defining a series with
    that timepoint is found.

    Returns a tuple of (base configuration path, base codename, timepoint
    key), or None if the name is not a series variant.
    """
    name = str(name)
    if SERIES_VARIANT_SEPARATOR in name:
        base, key = name.rsplit(SERIES_VARIANT_SEPARATOR, 1)
        base_stem = base.replace('.yml', '')
        if os.path.dirname(base_stem):
            if os.path.isabs(base_stem):
                path = f'{base_stem}.yml'
            else:
                path = f'{folder_path}/process/{base_stem}.yml'
        else:
            path = get_region_config_path(base_stem)
        return path, os.path.basename(base_stem), key
    name_stem = name.replace('.yml', '')
    if os.path.dirname(name_stem) or name.endswith('.yml'):
        return None
    configs = get_region_configs()
    if name_stem in configs:
        return None
    parts = name_stem.split('_')
    for i in range(len(parts) - 1, 0, -1):
        base = '_'.join(parts[:i])
        key = '_'.join(parts[i:])
        if base not in configs:
            continue
        path = get_region_config_path(base)
        if key in get_series_timepoints(_read_yaml_quietly(path)):
            return path, base, key
    return None


def build_series_variant_config(
    base_yaml: str,
    key: str,
    base_config: dict = None,
) -> dict:
    """Merge a series timepoint's overrides into its base configuration.

    The 'series' block itself is not carried into the variant.  A
    timepoint 'year' sets the variant's year.  Returns the merged
    configuration dictionary (not yet validated or set up for analysis).
    """
    if base_config is None:
        base_config = _read_yaml_quietly(base_yaml)
    if not isinstance(base_config, dict):
        raise ValueError(
            f'The series base configuration {base_yaml} could not be read.',
        )
    timepoints = get_series_timepoints(base_config)
    if key not in timepoints:
        raise ValueError(
            f"'{key}' is not a timepoint of the series defined in "
            f'{base_yaml}; configured timepoints are {list(timepoints)}.',
        )
    spec = timepoints[key]
    config = {
        k: v
        for k, v in base_config.items()
        if k not in ('series', 'description')
    }
    config = merge_overrides(config, spec.get('overrides'))
    if spec.get('year') is not None:
        config['year'] = spec['year']
    return config


def region_boundary_blurb_attribution(
    name,
    study_region_boundary,
    urban_region,
    urban_query,
):
    """Generate a blurb and attribution for the study region boundary."""
    sources = []
    layers = {}
    if (
        study_region_boundary == 'urban_query'
        or isinstance(study_region_boundary, dict)
        and 'data' in study_region_boundary
        and study_region_boundary['data'] == 'urban_query'
    ):
        blurb_1 = f"The study region boundary was defined using an SQL query that was run using ogr2ogr to import the corresponding features from {urban_region['name']} to the database."
        sources.append(
            f"{urban_region['name']} under {urban_region['licence']}",
        )
        if study_region_boundary['data'] == 'urban_query':
            layers['study_region_boundary'] = (
                f"{urban_region['name']} ({urban_query})"
            )
        else:
            layers['administrative_boundary'] = study_region_boundary[
                'citation'
            ]
            layers['urban_boundary'] = (
                f"{urban_region['name']} ({urban_query})"
            )
    else:
        blurb_1 = f"The study region boundary was defined and imported to the database using ogr2ogr with data sourced from [{study_region_boundary['source']} ({format_date(study_region_boundary['publication_date'], '%Y')})]({study_region_boundary['url']})."
        sources.append(
            f"{study_region_boundary['source']} under {study_region_boundary['licence']}",
        )
        layers['administrative_boundary'] = study_region_boundary['citation']
    if (
        'urban_intersection' in study_region_boundary
        and study_region_boundary['urban_intersection']
    ):
        blurb_2 = f""" The urban portion of {name} was identified using the intersection of the study region boundary and urban regions sourced from {urban_region['name']} published as {urban_region['citation']}."""
        sources.append(
            f"{urban_region['name']} under {urban_region['licence']}",
        )
        layers['urban_boundary'] = f"{urban_region['name']} ({urban_query})"
    else:
        blurb_2 = f""" This study region boundary was taken to represent the {name} urban region."""
    if urban_query:
        blurb_3 = f""" The SQL query used to extract urban areas from {urban_region['name']} was: {urban_query}."""
    else:
        blurb_3 = ''
    return {
        'blurb': blurb_1 + blurb_2 + blurb_3,
        'sources': set(sources),
        'layers': layers,
    }


def network_description(region_config):
    blurbs = []
    blurbs.append(
        f"""The [OSMnx](https://geoffboeing.com/2016/11/osmnx-python-street-networks/#) software package was used to derive an undirected [non-planar](https://geoffboeing.com/publications/osmnx-complex-street-networks/) active transport accessible network of edges (lines) and nodes (vertices, or intersections) for the buffered study region area using the following custom definition: **{region_config['network']['openstreetmap_query']}**.  This definition was used to retrieve matching data via Overpass API for {region_config['OpenStreetMap']['publication_date']}.""",
    )
    if region_config['network']['osmnx_retain_all']:
        blurbs.append(
            'The network was extracted using OSMnx with the "retain_all" parameter set to __True__.  This meant that all network segments were retained, including those that were not connected to the main network.  This could mean that isolated network segments could be included, which could be problematic for evaluating accessibility if these are not truly disconnected in reality; this should be considered when reviewing results.',
        )
    else:
        blurbs.append(
            'The network was extracted using OSMnx with the "retain_all" parameter set to __False__.  This meant that only the main connected network was retained. In many circumstances this is the appropriate setting, however please ensure this is appropriate for your study region, as networks on real islands may be excluded.',
        )
    if region_config['network']['polygon_iteration']:
        blurb = 'To account for multiple disconnected networks within the study region (for example, as may occur in a city spanning several islands), the network was extracted iteratively for each polygon of the study region boundary multipolygon. This meant that the network was extracted for each polygon, and then the resulting networks were combined to form the final network.'
        if isinstance(region_config['network']['connection_threshold'], int):
            blurb = f"""{blurb}.  Network islands were only included if meeting a minimum total network distance threshold set at {region_config['network']['connection_threshold']} metres. """
        blurbs.append(blurb)
    blurbs.append(
        f"""The OSMnx [consolidate_intersections()](https://osmnx.readthedocs.io/en/stable/osmnx.html#osmnx.simplification.consolidate_intersections) function was used to prepare a dataset of cleaned intersections with three or more legs, using a tolerance parameter of {region_config['network']['intersection_tolerance']} to consolidate network nodes within this distance as a single node.  This ensures that intersections that exist for representational or connectivity purposes (for example a roundabout, that may be modelled with multiple nodes but in effect is a single intersections) do not inflate estimates when evaluating street connectivity for active transport.""",
    )
    blurbs.append(
        'The derived network nodes and edges, and the dataset of cleaned intersections were stored in the PostGIS database.',
    )
    return ' '.join(blurbs)


def get_analysis_report_region_configuration(region_config, settings):
    """Generate the region configuration for the analysis report."""
    region_config['study_buffer'] = settings['project']['study_buffer']
    if (
        'urban_region' in region_config
        and region_config['urban_region'] is not None
        and (
            'urban_query' not in region_config
            or region_config['urban_query'] is None
        )
    ):
        if (
            'data' in region_config['urban_region']
            and '-where' in region_config['urban_region']['data']
        ):
            urban_query = region_config['urban_region']['data'].split(
                '-where',
            )[1]
            if urban_query == '':
                urban_query = None
        else:
            urban_query = None
    else:
        urban_query = None
    region_config['study_region_blurb'] = region_boundary_blurb_attribution(
        region_config['name'],
        region_config['study_region_boundary'],
        region_config['urban_region'],
        urban_query,
    )
    region_config['network']['description'] = network_description(
        region_config,
    )
    if 'data_type' in region_config['population'] and region_config[
        'population'
    ]['data_type'].startswith('vector'):
        region_config['population_grid_setup'] = (
            f'used the field "{region_config["population"]["vector_population_data_field"]}" to source estimates'
        )
    else:
        region_config['population_grid_setup'] = (
            f'grid had a resolution of {region_config["population"]["resolution"]} m',
        )
    region_config['__version__'] = __version__
    region_config['__environment__'] = __environment__
    region_config['folder_path'] = folder_path
    region_config['date_hhmm'] = date_hhmm
    region_config['authors'] = settings['documentation']['authors']
    return region_config


def format_date(date, format='%Y-%m-%d'):
    """Format date as string."""
    from datetime import date as datetime_date

    if isinstance(date, datetime_date):
        return date.strftime(format)
    else:
        return str(date)


def check_and_update_reporting_configuration(config):
    """Checks config reporting parameters and updates these if necessary."""
    reporting_default = {
        'templates': ['policy_spatial', 'policy', 'spatial'],
        'publication_ready': False,
        'study_region_context_basemap': 'satellite',
        'doi': None,
        'images': {
            1: {
                'file': 'Example image of a vibrant, walkable, urban neighbourhood - landscape.jpg',
                'description': 'Example image of a vibrant, walkable, urban neighbourhood with diverse people using active modes of transport and a tram (replace with a photograph, customised in region configuration)',
                'credit': 'Use your image & credit: e.g. Carl Higgs, Bing Image Creator, 2023',
            },
            2: {
                'file': 'Example image of a vibrant, walkable, urban neighbourhood - square.jpg',
                'description': 'Example image of a vibrant, walkable, urban neighbourhood with diverse people using active modes of transport and a tram (replace with a photograph, customised in region configuration)',
                'credit': 'Use your image & credit: e.g. Carl Higgs, Bing Image Creator, 2023',
            },
            3: {
                'file': 'Example image of climate resilient lively city watercolor-Square.jpg',
                'description': 'Example image of a climate-resilient, lively city (replace with an image for your city, customised in region configuration)',
                'credit': 'Use your image & credit: e.g. Eugen Resendiz, Bing Image Creator, 2023',
            },
            4: {
                'file': 'Example image of climate resilient lively city watercolor-Square.jpg',
                'description': 'Example image of a climate-resilient, lively city (replace with an image for your city, customised in region configuration)',
                'credit': 'Use your image & credit: e.g. Eugen Resendiz, Bing Image Creator, 2023',
            },
        },
        'languages': setup_default_language(config),
        'exceptions': {},
    }
    if 'reporting' not in config or config['reporting'] is None:
        reporting = reporting_default.copy()
        reporting['Notifications'] = [
            'No reporting section found in region configuration.  This is required for report generation.  A default parameterisation will be used for reporting in English.  To further customise for your region and requirements, please add and update the reporting section in your region\'s configuration file.',
        ]
    else:
        reporting = config['reporting'].copy()
        reporting['Notifications'] = list()
    for key in reporting_default.keys():
        if key not in reporting.keys():
            reporting[key] = reporting_default[key]
            reporting['Notifications'].append(
                f"\nNote: Reporting parameter '{key}' not found in region configuration.  Using default value of '{reporting_default[key]}'.  To further customise for your region and requirements, please add and update the reporting section in your region's configuration file.",
            )
        if isinstance(reporting_default[key], dict):
            for subkey in reporting_default[key]:
                if subkey not in reporting[key]:
                    reporting[key][subkey] = reporting_default[key][subkey]
                    reporting['Notifications'].append(
                        f"\nNote: Reporting parameter '{subkey}' under '{key}' was not found in region configuration.  Using default value of '{reporting_default[key][subkey]}'.  To further customise for your region and requirements, please add and update the reporting section in your region's configuration file.",
                    )
    if 'configuration' not in reporting:
        reporting['configuration'] = (
            '/home/ghsci/process/configuration/_report_configuration.xlsx'
        )
    config['reporting'] = reporting
    config['reporting'] = get_valid_languages(config)
    return reporting


def get_languages(
    reporting_config='/home/ghsci/process/configuration/_report_configuration.xlsx',
    validated=False,
):
    """Get validated languages available for reporting configuration."""
    languages = pd.read_excel(reporting_config, sheet_name='languages')
    if validated:
        languages = (
            languages.iloc[0:3, 1:]
            .set_index('name')
            .transpose()[['language', 'validated']]
            .query('validated == 1')[['language']]['language']
        )
        return languages
    else:
        languages = (
            languages.iloc[0:3, 1:]
            .set_index('name')
            .transpose()[['language', 'validated']]
        )
        print(
            '\nThe languages available for the current reporting templates are:\n',
        )
        print(
            '\n'.join(
                languages[['language', 'validated']]
                .reset_index()
                .apply(
                    lambda x: f"{x.iloc[0]} ({x.iloc[1].strip()}; {['Draft translation only', 'Validated'][x.iloc[2]]})",
                    axis=1,
                )
                .to_list(),
            ),
        )


def get_valid_languages(config):
    """Check if language is valid for given configuration."""
    from _utils import download_file

    no_language_warning = "No valid languages found in region configuration.  This is required for report generation.  A default parameterisation will be used for reporting in English.  To further customise for your region and requirements, please add and update the reporting section in your region's configuration file."
    default_language = setup_default_language(config)
    configured_languages = pd.read_excel(
        config['reporting']['configuration'],
        sheet_name='languages',
    ).columns[2:]
    configured_fonts = pd.read_excel(
        config['reporting']['configuration'],
        sheet_name='fonts',
    )
    configured_fonts['Language'] = configured_fonts['Language'].str.split(',')
    configured_fonts = configured_fonts.explode('Language')
    if config['reporting']['languages'] is None:
        config['reporting']['Notifications'].append(
            f'\nNote: {no_language_warning}',
        )
        languages = default_language
    else:
        languages = config['reporting']['languages']
    languages_configured = [x for x in languages if x in configured_languages]
    if len(languages_configured) == 0:
        config['reporting']['Notifications'].append(
            f'\nNote: {no_language_warning}',
        )
        languages = default_language
    else:
        if len(languages_configured) < len(languages):
            languages_not_configured = [
                x for x in languages if x not in configured_languages
            ]
            config['reporting']['Notifications'].append(
                f"\nNote: Some languages specified in this region's configuration file ({', '.join(languages_not_configured)}) have not been set up with translations in the report configuration 'languages' worksheet.  Reports will only be generated for those languages that have had prose translations set up ({', '.join(configured_languages)}).",
            )
    required_keys = {
        'country',
        'summary_policy',
        'summary_spatial',
        'summary_policy_spatial',
        'name',
        'context',
    }
    languages_configured_have_required_keys = [
        x for x in languages_configured if languages[x].keys() == required_keys
    ]
    if len(languages_configured_have_required_keys) < len(
        languages_configured,
    ):
        languages_configured_without_required_keys = [
            x
            for x in languages_configured
            if x not in languages_configured_have_required_keys
        ]
        missing_keys = {
            m: [x for x in required_keys if x not in languages[m].keys()]
            for m in languages_configured_without_required_keys
        }
        config['reporting']['Notifications'].append(
            f"""\nNote: Some configured languages ({languages_configured_without_required_keys}) do not have all the required keys ({missing_keys}).  These will be set up to use default values.""",
        )
        for language in languages_configured_without_required_keys:
            for key in required_keys:
                if key not in languages[language].keys():
                    languages[language][key] = default_language['English'][key]
    languages = {
        cl: languages[cl] for cl in languages if cl in configured_languages
    }
    for font_language in set(
        configured_fonts.loc[configured_fonts['Language'].isin(languages)][
            'Language'
        ],
    ):
        language_fonts_list = (
            configured_fonts.loc[
                configured_fonts['Language'] == font_language
            ]['File']
            .unique()
            .tolist()
        )
        if not all([os.path.exists(x) for x in language_fonts_list]):
            config['reporting']['Notifications'].append(
                f"\nNote: One or more fonts specified in this region's configuration file for the language {font_language} ({', '.join(language_fonts_list)}) do not exist.  This language will be skipped when generating maps, figures and reports until configured fonts can be located.  These may have to be downloaded and stored in the configured location.",
            )
            # languages = {
            #     f: languages[f] for f in languages if f != font_language
            # }
    config['reporting']['languages'] = languages
    return config['reporting']


def setup_default_language(config):
    """Setup and return languages for given configuration."""
    languages = {
        'English': {
            'name': config['name'],
            'country': config['country'],
            'summary_policy': 'After reviewing policy indicator results for your city, provide a contextualised summary by modifying the "summary_policy" text for each configured language within the region configuration file.',
            'summary_spatial': 'After reviewing spatial indicator results for your city, provide a contextualised summary by modifying the "summary_spatial" text for each configured language within the region configuration file.',
            'summary_policy_spatial': 'After reviewing both the policy and spatial indicator results for your city, provide a contextualised summary by modifying the "summary_policy_spatial" text for each configured language within the region configuration file.',
            'context': [
                {'City context': [{'summary': None}, {'source': None}]},
                {
                    'Demographics and health equity': [
                        {'summary': None},
                        {'source': None},
                    ],
                },
                {
                    'Environmental disaster context': [
                        {'summary': None},
                        {'source': None},
                    ],
                },
                {
                    'Levels of government': [
                        {'summary': None},
                        {'source': None},
                    ],
                },
                {'Additional context': [{'summary': None}, {'source': None}]},
            ],
        },
    }
    return languages


def generate_policy_report(
    path: str | os.PathLike = None,
    options: dict = {'language': 'English'},
):
    """
    Generate a policy report for a completed policy checklist.

    Optionally advanced reporting configuration parameters can be supplied.

    Examples
    --------
    ghsci.generate_policy_report(xlsx)
    ghsci.generate_policy_report(xlsx,options={'summary_policy':'A summary of the policy indicator results for your city.'})
    ghsci.generate_policy_report(xlsx,options={'language':'Spanish - Spain','summary_policy':'Un resumen de los resultados de indicadores de políticas para su ciudad.'})

    Optionally specify 'context', 'images', and 'exceptions' as per the reporting configuration in the GHSCI example region configuration file, using a Python dictionary format.

    Applied example
    ---------------
    ghsci.generate_policy_report(
        './data/policy_review/2024-06-17 - Oman/Urban policy checklist_1000 Cities Challenge_Oman, 240616 - Muscat.xlsx',
        options={
            'language': 'Arabic',
            'exceptions': {
                'author_names': 'Amal Al Siyabi, Ruth M. Mabry, Huda Al Siyabi and Gustavo de Siqueira'
            },
            'context': [
                {
                    'City context': [
                        {
                            'summary': "Muscat, the nation’s capital is the country’s major interface with the world through its international airport and international cruise terminal. It’s diversified economic base is expanding covering new industrial and logistics development, new innovative technologies and the further growth of its services and tourism sector."
                        },
                        {
                            'source': 'Add any citations used here.'
                        }
                    ]
                },
                {
                    'Demographics and health equity': [
                        {
                            'summary': "The population of Muscat governorate is expected to expand from nearly 1.5 million in 2022 to 2.5 by 2040, approximately a quarter of the population of the country. About 40% of the population are Omani nationals.  An integrated system of social protection provides support to eligible households and individuals among vulnerable sub-populations."
                        },
                        {
                            'source': 'Add any citations used here.'
                        }
                    ]
                },
                {
                    'Environmental disaster context': [
                        {
                            'summary': "Sea level rise along with increased storm intensities will impact coastal areas with increased risks of fooding, retreating shorelines, and salination of coastal aquifers. As a hot and arid region, with climate change, Muscat is also experiencing higher temperatures and more frequent heatwaves. "
                        },
                        {
                            'source': 'Add any citations used here.'
                        }
                    ]
                },
                {
                    'Levels of government': [
                        {
                            'summary': "The policy checklist for Muscat encompasses government actions at the national level with limited actions at the governorate level as the strong centralised government gradually decentralizes local development processes as envisioned in the country’s Vision 2040. "
                        },
                        {
                            'source': 'Add any citations used here.'
                        }
                    ]
                },
                {
                    'Additional context': [
                        {
                            'summary': ''
                        },
                        {
                            'source': 'Add any citations used here.'
                        }
                    ]
                }
            ],
            'images': {
                1: {
                    'file': 'Oman_pictures/Muscat3-21x10.jpg',
                    'description': 'Muscat, Oman',
                    'credit': '© 2015 ChameleonsEye/Shutterstock.com'
                },
                2: {
                    'file': 'Oman_pictures/Muscat2-21x10.jpg',
                    'description': 'Muscat, Oman',
                    'credit': '© 2020 Caroline Ericson/Shutterstock.com'
                },
                3: {
                    'file': 'Oman_pictures/Muscat1-1x1.jpg',
                    'description': 'Muscat, Oman',
                    'credit': '© 2018 Glen Berlin/Shutterstock.com'
                },
                4: {
                    'file': 'Oman_pictures/Muscat4-1x1.jpg',
                    'description': 'Muscat, Oman',
                    'credit': '© 2020 The Road Provides/Shutterstock.com'
                }
            },
            'summary': "In Muscat, the policy review indicates a fairly comprehensive policy framework; the policy presence score could be improved by aligning walkability and destination access policies with global evidence. Identifying measurable policy targets and improving others to better align with healthy city principles could increase the policy quality score."
        }
    )
    """
    from policy_report import generate_policy_report

    # generate report
    report = generate_policy_report(path, options)
    return report


TABLE_READING_OPTIONS = (
    'sheet',
    'header',
    'skiprows',
    'skipfooter',
    'usecols',
    'names',
    'dtype',
    'encoding',
)


def read_table(spec: dict) -> pd.DataFrame:
    """
    Read a CSV or Excel table as configured, e.g. an original data release.

    'data' is a path relative to the project data directory (or absolute).
    Optional reading options ('sheet', 'header', 'skiprows', 'skipfooter',
    'usecols', 'names', 'dtype', 'encoding') are passed to pandas; other
    keys are ignored.  A CSV that is not UTF-8 encoded is read as
    Windows-1252 unless an encoding is configured.  A list of sheets is read and concatenated, so that a table
    released across several worksheets (as ABS releases often are, owing to
    the worksheet row limit) may be read as one.  Rows that are entirely
    empty are dropped.
    """
    options = {
        key: value
        for key, value in dict(spec).items()
        if key in TABLE_READING_OPTIONS
    }
    data = spec['data']
    path = data if os.path.isabs(data) else f'{data_path}/{data}'
    if not os.path.isfile(path):
        raise FileNotFoundError(f'The table {path} could not be located.')
    extension = os.path.splitext(path)[1].lower()
    excel = extension in ('.xls', '.xlsx', '.xlsm')
    if excel:
        # a legacy workbook is identified by its content, not its
        # extension: some releases are legacy workbooks named '.xlsx'
        with open(path, 'rb') as f:
            legacy = f.read(8) == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
        if legacy:
            try:
                import xlrd  # noqa: F401
            except ImportError:
                raise ImportError(
                    f'{os.path.basename(path)} is a legacy Excel (.xls) '
                    'workbook, which cannot be read in this environment; '
                    'please open and re-save it in .xlsx format, and '
                    'update the configured path.',
                )
    if excel:
        sheet = options.pop('sheet', 0)
        if isinstance(sheet, (list, tuple)):
            table = pd.concat(
                [pd.read_excel(path, sheet_name=s, **options) for s in sheet],
                ignore_index=True,
            )
        else:
            table = pd.read_excel(path, sheet_name=sheet, **options)
    else:
        options.pop('sheet', None)
        if options.get('skipfooter'):
            options['engine'] = 'python'
        try:
            table = pd.read_csv(path, **options)
        except UnicodeDecodeError:
            if 'encoding' in options:
                raise
            # CSV releases are not always UTF-8 encoded (e.g. ABS releases
            # whose copyright footnote is Windows-1252 encoded)
            print(
                f'  Note: {os.path.basename(path)} is not UTF-8 encoded; '
                "reading it as Windows-1252 (configure 'encoding' to "
                'specify otherwise).',
            )
            table = pd.read_csv(path, encoding='cp1252', **options)
    return table.dropna(how='all')


def access_profile_labels(
    indicators,
    values=None,
    phrases: dict = None,
    locale_profile=None,
    wrap_width: int = 12,
) -> list:
    """Assemble access profile indicator labels, ready for display.

    Labels are wrapped, annotated with the minimum area of large public
    open and green space, and (where values are supplied) appended with
    access percentages formatted using the locale's own percent pattern
    with one decimal place.  Labels are shaped and reordered for
    right-to-left display only once fully assembled (see
    _report_locales.mpl_text).
    """
    import copy

    from _utils import mpl_text, wrap
    from babel import Locale
    from babel.numbers import format_percent
    from babel.units import format_unit

    phrases = phrases or {}
    indicators = list(indicators)
    try:
        labels = [
            '\n'.join(wrap(r, wrap_width, break_long_words=False))
            for r in indicators
        ]
    except Exception:
        labels = [str(r) for r in indicators]
    locale_code = phrases.get('locale', 'en')
    for phrase_key, area in [
        ('Large public open space', 1.5),
        ('Large public green space', 1),
    ]:
        target = phrases.get(phrase_key)
        if target is not None:
            for i, indicator in enumerate(indicators):
                if indicator == target:
                    labels[
                        i
                    ] += f"\n({format_unit(area, 'area-hectare', locale=locale_code)})"
                    break
    if values is not None:
        # e.g. '9.6%', '9,6 %', '%9,6'
        locale = Locale.parse(locale_code)
        percent_pattern = copy.copy(locale.percent_formats[None])
        percent_pattern.frac_prec = (1, 1)
        for i, value in enumerate(values):
            if value is None or np.isnan(value):
                continue
            pct = format_percent(
                value / 100,
                format=percent_pattern,
                locale=locale,
            )
            if labels[i].endswith(')'):
                labels[i] = f'{labels[i][:-1]}; {pct})'
            else:
                labels[i] += f'\n({pct})'
    return [mpl_text(label, locale_profile) for label in labels]


def style_access_profile_axes(
    ax,
    angles,
    labels: list,
    title: str,
    phrases: dict = None,
    locale_profile=None,
    textsize: int = 10,
) -> None:
    """Apply the access profile layout to a polar axis.

    Sets the orientation and radial extent, indicator labels, percentage
    reference rings and the centre title shared by the single region and
    longitudinal access profiles.
    """
    from _utils import mpl_text

    phrases = phrases or {}
    ax.set_theta_offset(1.2 * np.pi / 2)
    ax.set_ylim(-50, 125)
    ax.set_xticks(angles)
    ax.set_xticklabels(labels, size=textsize)
    # Remove lines for polar axis (x)
    ax.xaxis.grid(False)
    # Put grid lines for radial axis (y) at 0, 25, 50, 75 and 100
    ax.set_yticklabels([])
    ax.set_yticks([0, 25, 50, 75, 100])
    # Remove spines
    ax.spines['start'].set_color('none')
    ax.spines['polar'].set_color('none')
    # Add extra space around the labels for the ticks of the x axis
    for tick in ax.xaxis.get_major_ticks():
        tick.set_pad(10)
    for num in [0, 50, 100]:
        ax.text(
            -0.2 * np.pi / 2,
            num,
            f'{num}%',
            ha='center',
            va='center',
            bbox=dict(
                facecolor='white',
                edgecolor='none',
                alpha=0.4,
                pad=0.15,
            ),
            size=textsize,
        )
    # Explain the meaning of the bars in the centre of the plot
    ax.text(
        angles[0],
        -50,
        mpl_text(
            title.format(city_name=phrases.get('city_name', '')),
            locale_profile,
            wrap_width=13,
            rewrap=True,
        ),
        rotation=0,
        ha='center',
        va='center',
        size=textsize,
        zorder=12,
    )


class Region:
    """A class for a study region (e.g. a city) that is used to load and store parameters contained in a yaml configuration file.  There are two pathways for locating the configuration file: (1) if a bare codename is supplied (e.g. 'ES_Las_Palmas_2025'), it is looked up among the configured regions, which are those kept with the data they describe under process/data --- in a 'configuration' folder within a study region's data folder, or directly in the data folder --- along with any in process/configuration/regions (see get_region_configs); (2) if a path containing directory separators is supplied it is treated as a path relative to the process directory (e.g. 'data/MX/MX_Mexicali_2025.yml'), or as an absolute path.  Supplying the path is how to load a region whose codename is defined by more than one configuration file.  In either case the codename is derived from the filename stem and the full resolved path is stored in config['yaml']."""

    def __init__(self, name):
        from validate_config import validate_config_dict, validate_yaml_schema

        # A series variant (see resolve_series_variant) is a base
        # configuration with one timepoint's overrides merged in
        variant = resolve_series_variant(name)
        if variant is not None:
            base_yaml, base_codename, variant_key = variant
            self.codename = series_variant_codename(base_codename, variant_key)
            self.yaml = base_yaml
            listed_codename = base_codename
        else:
            name_stem = name.replace('.yml', '')
            self.codename = os.path.basename(name_stem)
            _dir = os.path.dirname(name_stem)
            if _dir:
                if os.path.isabs(name_stem):
                    self.yaml = f'{name_stem}.yml'
                else:
                    self.yaml = f'{folder_path}/process/{name_stem}.yml'
            else:
                self.yaml = get_region_config_path(self.codename)
            listed_codename = self.codename
        # A codename that has been retired is reported with advice on what
        # replaced it.  Where its configuration is still present it is still
        # loaded, so that results analysed under it can be revisited or
        # compared; only where nothing resolves is the advice all that can
        # be offered, rather than prompting to initialise a new region.
        if listed_codename in RETIRED_CODENAMES:
            print(retired_codename_notice(listed_codename, self.yaml))
            if not os.path.isfile(self.yaml):
                self.config = None
                return None
        self.schema = f'{config_path}/regions/region-json-schema.json'
        if variant is not None:
            self.config = self._load_series_variant(
                base_codename,
                variant_key,
                validate_config_dict,
            )
        elif validate_yaml_schema(self.yaml, self.schema):
            self.config = load_yaml(self.yaml)
            self.validated = True
            self.config['yaml'] = self.yaml
            self._series_notice()
        else:
            self.config = None
            print(
                f"Schema validation failed for {self.codename}.yml. Please fix the configuration errors before proceeding.",
            )
        if self.config is None:
            return None
        self._check_required_configuration_parameters()
        # if self._check_required_configuration_parameters() is None:
        #     return None
        self.name = self.config['name']
        self.config = self._region_dictionary_setup(folder_path)
        if self.config is None:
            return None
        self.adbc_uri = self.get_adbc_uri()
        self.engine = self.get_engine()
        self.tables = self.get_tables()
        self.config['data_check_failures'] = self._run_data_checks()
        if self.config['data_check_failures'] is not None:
            if self._analysis_has_run():
                # Analysis has been run, so the results of this region
                # remain usable (e.g. for comparison or reporting) even
                # though data configured as an input for analysis can no
                # longer be located.
                print(
                    f'\nWarning: {self.config["data_check_failures"]}'
                    'Analysis has previously been run for this region, '
                    'so its results remain available; however, re-running '
                    'analysis will require the configured data.\n',
                )
            else:
                raise Exception(self.config['data_check_failures'])
        self.log = f"{self.config['region_dir']}/__{self.name}__{self.codename}_processing_log.txt"
        # The configuration file is reported along with the output
        # directory, so that it is always clear which of the possible
        # configuration locations a region has been loaded from.
        self.header = (
            f'\n{self.name} ({self.codename})\n\n'
            'Configuration file:\n'
            f"  {self.yaml.replace(f'{folder_path}/', '')}\n\n"
            'Output directory:\n'
            f"  {self.config['region_dir'].replace('/home/ghsci/', '')}\n"
        )
        self.bbox = self.get_bbox()
        # Indicator definitions are loaded per region rather than shared from
        # the module-level 'indicators' dictionary, which get_indicators()
        # would otherwise mutate --- leaking one region's results into the
        # next when more than one region is loaded in a single session.
        _indicators_file = (
            'indicators-ee.yml'
            if (self.config.get('gee') and os.environ.get('GHSCI_EE'))
            else 'indicators.yml'
        )
        self.indicators = load_yaml(f'{config_path}/{_indicators_file}')

    def _load_series_variant(self, base_codename, key, validate):
        """Load, merge and validate the configuration of a series variant.

        The merged configuration records its provenance under
        'series_variant' (archived with the analysis parameters), and its
        'yaml' entry as '{base configuration path}::{key}' so that it can
        be reconstructed from that string alone.
        """
        if not os.path.isfile(self.yaml):
            print(
                f'\nThe configuration file {self.yaml} defining the series '
                f'variant {self.codename} could not be located.\n',
            )
            return None
        base_config = load_yaml(self.yaml)
        config = build_series_variant_config(self.yaml, key, base_config)
        if not validate(config, self.schema):
            print(
                f'Schema validation failed for the series variant '
                f'{self.codename} (timepoint {key} of {base_codename}.yml).  '
                'Please check the overrides configured for this timepoint.',
            )
            return None
        series = base_config.get('series') or {}
        spec = get_series_timepoints(base_config)[key]
        config['series_variant'] = {
            'base': base_codename,
            'key': key,
            'label': str(spec.get('label', key)),
            'type': series.get('type', 'longitudinal'),
            'overrides': sorted((spec.get('overrides') or {}).keys()),
        }
        self.validated = True
        config['yaml'] = f'{self.yaml}{SERIES_VARIANT_SEPARATOR}{key}'
        return config

    def _series_notice(self):
        """Advise that a loaded configuration defines series variants."""
        timepoints = get_series_timepoints(self.config)
        if not timepoints:
            return None
        variants = [
            series_variant_codename(self.codename, key) for key in timepoints
        ]
        print(
            f'\nNote: {self.codename} defines a series of {len(variants)} '
            f'variants ({", ".join(variants)}).  The base configuration has '
            'been loaded; to analyse a variant, load it by its codename '
            f"(e.g. ghsci.Region('{variants[0]}')), or view the series using "
            f"ghsci.describe_series('{self.codename}').\n",
        )

    def _check_required_configuration_parameters(
        self,
        required=['name', 'year', 'country'],
    ):
        """Check required parameters are configured."""
        for key in required:
            if key not in self.config or self.config[key] is None:
                print(
                    f'\n{self.codename}.yml error: The required parameter "{key}" has not yet been configured.  Please check the configured settings before proceeding with analysis for this region.\n',
                )
                return None

    def _ee_authentication_reachable(self, timeout=3) -> bool:
        """Check the Earth Engine authentication endpoint can be reached.

        Initialising Earth Engine refreshes its credentials against Google's
        OAuth endpoint, and does so without a timeout: where a container has
        no route to it, loading a study region configuration would otherwise
        appear to hang for minutes before reporting that Earth Engine will be
        skipped.  A brief connection attempt establishes that in seconds.
        """
        import socket

        if any(
            os.environ.get(x)
            for x in ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy')
        ):
            # a proxy is configured, so a direct connection is not the test
            return True
        try:
            socket.create_connection(
                (EE_AUTHENTICATION_HOST, 443),
                timeout=timeout,
            ).close()
        except OSError as e:
            print(
                f'\nCould not reach {EE_AUTHENTICATION_HOST} to '
                f'authenticate with Google Earth Engine ({e}).  Please '
                "check this container's network connection if Earth "
                'Engine indicators are required.\n',
            )
            return False
        return True

    def _ee_check(self, r):
        if ('gee' in r) and (r['gee'] is True):
            if not self._ee_authentication_reachable():
                return False
            try:
                import filecmp

                import ee

                ee.Initialize()

                # Replace configuration files with Earth Engine templates if different
                template_files = [
                    'indicators-ee.yml',
                ]
                for file in template_files:
                    template_path = f'{config_path}/templates/{file}'
                    dest_path = f'{config_path}/{file}'
                    if os.path.exists(template_path):
                        # Only copy if files are different or destination doesn't exist
                        if not os.path.exists(dest_path) or not filecmp.cmp(
                            template_path,
                            dest_path,
                            shallow=False,
                        ):
                            shutil.copy2(template_path, dest_path)
                            print(
                                f'Updated process/configuration/{file} with Earth Engine template version',
                            )

                return True
            except Exception as e:
                print(
                    f'Optional Earth Engine indicator processing will be skipped. To process Earth Engine indicators, ensure the global-indicators-ee launcher has been used.Error: {e}\n',
                )
                return False
        else:
            return False

    def _region_dictionary_setup(self, folder_path):
        """Set up region configuration dictionary."""
        codename = self.codename
        r = self.config.copy()
        r['codename'] = codename
        study_buffer = settings['project']['study_buffer']
        units = settings['project']['units']
        buffered_urban_study_region = (
            f'urban_study_region_{study_buffer}{units}'
        )
        r['crs_srid'] = f"{r['crs']['standard']}:{r['crs']['srid']}"
        r['region_dir'] = (
            f'{folder_path}/process/data/_study_region_outputs/{codename}'
        )
        if r['study_region_boundary']['data'] != 'urban_query':
            r['study_region_boundary'][
                'data'
            ] = f"{data_path}/{r['study_region_boundary']['data']}"
        r['gee'] = self._ee_check(r)
        # backwards compatibility with configuration v4.2.2 template 'ghsl_urban_intersection' parameter
        if 'ghsl_urban_intersection' in r['study_region_boundary']:
            r['study_region_boundary']['urban_intersection'] = r[
                'study_region_boundary'
            ].pop('ghsl_urban_intersection')
        r['urban_region'] = self._region_data_setup(
            r,
            'urban_region',
            data_path,
        )
        if r['urban_region']['data'].startswith('Not required'):
            r['urban_query'] = None
            if r['study_region_boundary']['data'] == 'urban_query':
                sys.exit(
                    'Study region has been configured to use the "urban_query" parameter, but urban region data does not appear to have been defined.',
                )
        if 'urban_query' not in r:
            r['urban_query'] = None
        r['buffered_urban_study_region'] = buffered_urban_study_region
        r['db'] = codename.lower()
        r['dbComment'] = (
            f'Liveability indicator data for {codename} {r["year"]}.'
        )
        r['db_host'] = settings['sql']['db_host']
        r['db_port'] = settings['sql']['db_port']
        r['db_user'] = settings['sql']['db_user']
        r['db_pwd'] = settings['sql']['db_pwd']
        r = self._population_data_setup(r)
        r['OpenStreetMap'] = self._region_data_setup(
            r,
            'OpenStreetMap',
            data_path,
        )
        if r['OpenStreetMap'] is None:
            return None
        r['OpenStreetMap']['publication_date'] = (
            str(r['OpenStreetMap']['publication_date'])
            .replace('-', '')
            .replace('/', '')
            .replace(' ', '')
        )
        r['osm_prefix'] = f"osm_{r['OpenStreetMap']['publication_date']}"
        r['OpenStreetMap'][
            'osm_region'
        ] = f'{r["region_dir"]}/{codename}_{r["osm_prefix"]}.pbf'
        # Legacy top-level public_open_space entry (implies replacement of
        # OpenStreetMap-derived open space)
        if (
            'public_open_space' in r
            and 'data' in r['public_open_space']
            and r['public_open_space']['data'] is not None
        ):
            r['public_open_space'][
                'data'
            ] = f"{data_path}/{r['public_open_space']['data']}"
        _resolve_custom_data_paths(r.get('points_of_interest'))
        areas_of_interest = r.get('areas_of_interest')
        if isinstance(areas_of_interest, dict):
            _resolve_custom_data_paths(
                {
                    key: areas_of_interest[key]
                    for key in ('public_open_space', 'blue_space')
                    if key in areas_of_interest
                },
            )
        r['codename_poly'] = f'{r["region_dir"]}/poly_{r["db"]}.poly'
        r = self._network_data_setup(r)
        _warn_deprecated_parameters(r, codename)
        r = self._sampling_setup(r)
        if r['sampling']['custom_sample_points_only'] and not (
            _is_pipeline_step()
        ):
            # the sampling step (_07) prints it once in the processing log
            print(custom_sample_points_only_caution(codename))
        r['gpkg'] = f'{r["region_dir"]}/{codename}_{study_buffer}m_buffer.gpkg'
        r['point_summary'] = 'indicators_sample_points'
        r['grid_summary'] = self._setup_grid_summary(r)
        r['city_summary'] = 'indicators_region'
        if 'custom_aggregations' not in r:
            r['custom_aggregations'] = {}
        r = self._backwards_compatability_parameter_setup(r)
        r = get_analysis_report_region_configuration(r, settings)
        r['reporting'] = check_and_update_reporting_configuration(r)
        return r

    def _sampling_setup(self, r):
        """Set up optional sampling configuration, resolving any data paths.

        By default, sample points are only generated along the network where
        it intersects areas with population data coverage.  The optional
        'sampling' configuration allows areas lacking population estimates
        (e.g. new developments post-dating a census) to also be sampled,
        and/or user-defined custom sample point locations to be analysed,
        optionally in place of those generated along the network
        ('custom_sample_points_only').
        """
        sampling = r.get('sampling') or {}
        unpopulated = sampling.get('sample_unpopulated_areas', False)
        if isinstance(unpopulated, str) and unpopulated.strip() != '':
            sampling['sample_unpopulated_areas'] = f'{data_path}/{unpopulated}'
        else:
            sampling['sample_unpopulated_areas'] = unpopulated is True
        custom_points = sampling.get('custom_sample_points')
        if isinstance(custom_points, str) and custom_points.strip() != '':
            sampling['custom_sample_points'] = f'{data_path}/{custom_points}'
        else:
            sampling['custom_sample_points'] = None
        if not isinstance(
            sampling.get('custom_sample_points_snap_tolerance'),
            (int, float),
        ):
            sampling['custom_sample_points_snap_tolerance'] = 500
        only = sampling.get('custom_sample_points_only', False) is True
        if only and sampling['custom_sample_points'] is None:
            raise ValueError(
                "The sampling configuration sets 'custom_sample_points_only: "
                "true', but no 'custom_sample_points' are configured, so "
                'there would be no sample points to analyse.  Provide the '
                'path to a custom sample point layer, or remove '
                "'custom_sample_points_only'.",
            )
        sampling['custom_sample_points_only'] = only
        r['sampling'] = sampling
        return r

    def _setup_grid_summary(self, config):
        """Set up grid summary dataset name."""
        if (
            'custom_population' in config['population']
            and config['population']['custom_population'] is not None
            and 'custom_aggregations' in config
            and config['population']['custom_population']
            in config['custom_aggregations']
        ):
            grid_summary = (
                f'indicators_{config['population']['custom_population']}'
            )
            config['population']['name'] = config['population'][
                'custom_population'
            ]
        elif (
            'population_grid' in config
            and config['population_grid'] is not None
        ):
            grid_summary = config['population_grid'].replace(
                'population',
                'indicators',
            )
        else:
            raise Exception(
                'Population grid configuration failed. Please check population configuration in region yaml file.',
            )
        return grid_summary

    def _stable_grid_ids(self) -> bool:
        """Whether population grid cells take position-derived identifiers.

        Used for series variants, whose population grids (e.g. for
        different years) must share grid_id values for comparison over
        time, or where 'population: stable_grid_id' is set to true.
        Otherwise grid_id is assigned in load order, as previously.
        """
        population = self.config.get('population')
        configured = (
            population.get('stable_grid_id')
            if isinstance(population, dict)
            else None
        )
        if configured is not None:
            return configured is True
        return self.config.get('series_variant') is not None

    def _extract_data_path(self, data_str):
        """Strip optional '-where' clause and colon-delimited layer suffix from a data path string."""
        if '-where ' in data_str:
            data_str = data_str.split('-where ')[0]
        return data_str.split(':')[0].strip()

    def _verify_data_dir(
        self,
        data_dir,
        verify_file_extension=None,
        allow_vsi_paths=False,
    ) -> dict:
        """Return true if supplied data directory exists, optionally checking for existance of at least one file matching a specific extension within that directory."""
        data_dir = self._extract_data_path(data_dir)
        if '.zip' in data_dir and not data_dir.endswith('.zip'):
            if allow_vsi_paths and self.check_vsi_path(data_dir):
                return {
                    'data': data_dir,
                    'exists': True,
                }
            else:
                if os.path.isfile(data_dir.split('.zip')[0] + '.zip'):
                    return {
                        'data': data_dir,
                        'exists': True,
                    }
        path_exists = os.path.exists(data_dir)
        if verify_file_extension is None or path_exists is False:
            return {
                'data': data_dir,
                'exists': path_exists,
            }
            # If False: f'The configured file in datasets.yml could not be located at {data_dir}.  Please check file and configuration of datasets.yml.',
        else:
            if os.path.isfile(data_dir):
                return {
                    'data': data_dir,
                    'exists': True,
                }
            else:
                check = any(
                    File.endswith(verify_file_extension)
                    for File in os.listdir(data_dir)
                )
                return {
                    'data': data_dir,
                    'exists': f'{check} ({verify_file_extension})',
                }

    def _verify_data(
        self,
        data,
        verify_file_extension=None,
        allow_vsi_paths=False,
    ) -> dict:
        """Return true if supplied data directory exists, optionally checking for existance of at least one file matching a specific extension within that directory."""
        data = self._extract_data_path(data)
        if '.zip' in data and not data.endswith('.zip'):
            if allow_vsi_paths and self.check_vsi_path(data):
                return {
                    'data': data,
                    'exists': True,
                }
            else:
                if os.path.isfile(data.split('.zip')[0] + '.zip'):
                    return {
                        'data': data,
                        'exists': True,
                    }
        path_exists = os.path.exists(data)
        if verify_file_extension is None or path_exists is False:
            return {
                'data': data,
                'exists': path_exists,
            }
            # If False: f'The configured file in datasets.yml could not be located at {data}.  Please check file and configuration of datasets.yml.',
        else:
            if os.path.isfile(data):
                return {
                    'data': data,
                    'exists': True,
                }
            else:
                check = any(
                    File.endswith(verify_file_extension)
                    for File in os.listdir(data)
                )
                return {
                    'data': data,
                    'exists': f'{check} ({verify_file_extension})',
                }

    def check_vsi_path(self, vsi_path):
        """Check if a file exists (eg shape file within a zip file directory structure) at a given VSI path using ogrinfo."""
        import subprocess as sp

        try:
            # -so: Summary Only (prevents dumping all features to console)
            # -q:  Quiet mode (suppresses standard info/headers)
            result = sp.run(
                ['ogrinfo', '-so', '-q', vsi_path],
                capture_output=True,
                text=True,
            )

            # returncode 0 means the file was found and is a valid OGR source
            return result.returncode == 0
        except FileNotFoundError:
            print('Error: ogrinfo command not found. Is GDAL installed?')
            return False

    # Set up region data
    def _region_data_setup(
        self,
        region_config,
        data,
        data_path=None,
    ):
        """Check data configuration for regions and make paths absolute."""
        try:
            if isinstance(region_config, dict) and 'codename' in region_config:
                region = region_config['codename']
            else:
                region = self.codename
            if data not in region_config:
                region_config[data] = None
            if isinstance(region_config[data], str):
                # The value is the name of an entry in datasets.yml, an
                # optional user-created file in process/configuration/ (no
                # longer shipped).  Defining the dataset inline as a
                # mapping in {region}.yml is the recommended approach - see
                # process/data/examples/ES_Las_Palmas_2025/.
                if data not in datasets or datasets[data] is None:
                    print(
                        f"\n{region}.yml error: {data} is configured as '{region_config[data]}', the name of a shared dataset entry, but no '{data}' section is defined in an optional process/configuration/datasets.yml.  Either create that file with the referenced entry, or define the {data} dataset inline in {region}.yml as a mapping (recommended; see process/data/examples/ES_Las_Palmas_2025/).\n",
                    )
                    return None
                elif region_config[data] is None:
                    print(
                        f'\n{region}.yml error: The entry for {data} does not appear to have been defined.  This parameter is required for analysis.  Please define it in {region}.yml (inline, as a mapping - recommended) or as a named entry in process/configuration/datasets.yml.\n',
                    )
                    return None
                elif datasets[data][region_config[data]] is None:
                    print(
                        f'\n{region}.yml error: The configured entry for {region_config[data]} under {data} within datasets.yml does not appear to be associated within any values.  Please check and amend the specification for this entry within datasets.yml , or the configuration within {region}.yml to proceed. (is this entry and its records indented as per the provided example?)\n',
                    )
                    return None
                data_dictionary = datasets[data][region_config[data]].copy()
            else:
                if data == 'urban_region' and region_config[data] is None:
                    urban_region_checks = [
                        self.config['study_region_boundary'][
                            'urban_intersection'
                        ],
                        'covariate_data' in self.config
                        and self.config['covariate_data'] == 'urban_query',
                    ]
                    if any(urban_region_checks):
                        data_dictionary = {'data': None, 'citation': ''}
                    else:
                        # print(
                        #     f'Configuration for {data} not found in configuration file; skipping...',
                        # )
                        data_dictionary = {
                            'data': 'Not required (neither urban region intersection or covariates referenced)',
                            'citation': '',
                        }
                else:
                    data_dictionary = region_config[data].copy()
            data_dictionary = _normalise_data_key(
                data_dictionary,
                region,
                data,
            )
            if 'citation' not in data_dictionary:
                if data != 'OpenStreetMap':
                    sys.exit(
                        f"\n{region}.yml error: No citation record has been configured for the {data} dataset configured for this region.  Please add a 'citation' entry to its definition (see process/data/examples/ES_Las_Palmas_2025/).\n",
                    )
                elif 'source' not in data_dictionary:
                    data_dictionary['citation'] = (
                        f'OpenStreetMap Contributors ({str(data_dictionary["publication_date"])[:4]}). {data_dictionary["url"]}'
                    )
                else:
                    data_dictionary['citation'] = (
                        f'OpenStreetMap Contributors.  {data_dictionary["source"]} ({str(data_dictionary["publication_date"])[:4]}). {data_dictionary["url"]}'
                    )
            if ('data' not in data_dictionary) or (
                data_dictionary['data'] is None
            ):
                print(
                    f"{region}.yml error: The 'data' entry for {data} does not appear to have been defined.  This parameter is required for analysis of {region}, and is used to locate a required dataset cross-referenced in {region}.yml.  Please check the configured settings before proceeding.",
                )
                return None
            not_required = data_dictionary['data'].startswith(
                'Not required',
            )
            if data_path is not None and not not_required:
                data_dictionary['data'] = (
                    f"{data_path}/{data_dictionary['data']}"
                )
            return data_dictionary
        except Exception as e:
            sys.exit(f'Data Check error with {data}: {e}')

    def _population_data_setup(self, r):
        r['population'] = self._region_data_setup(r, 'population', data_path)
        if r['population'] is None:
            return None
        r['population_grid_field'] = 'pop_est'
        if r['population']['data_type'].startswith('raster'):
            resolution = f"{r['population']['resolution'].replace(' ', '')}_{r['population']['year_target']}".lower()
        elif r['population']['data_type'].startswith('vector'):
            if 'alias' not in r['population']:
                if 'resolution' in r['population']:
                    r['population']['alias'] = r['population']['resolution']
                else:
                    r['population']['alias'] = ''
            resolution = f"{r['population']['alias']}_{r['population']['vector_population_data_field']}".lower()
            r['population_grid_field'] = (
                f"pop_est_{r['population']['vector_population_data_field'].lower()}"
            )
        else:
            resolution = ''
        r['population_grid'] = f'population_{resolution}'.lower()
        if 'population_denominator' not in r['population']:
            r['population']['population_denominator'] = r[
                'population_grid_field'
            ].lower()
        else:
            r['population']['population_denominator'] = r['population'][
                'population_denominator'
            ].lower()
        r['population'][
            'crs_srid'
        ] = f'{r["population"]["crs_standard"]}:{r["population"]["crs_srid"]}'
        return r

    def _network_data_setup(self, r):
        if 'network' not in r or r['network'] is None:
            r['network'] = {'intersection_tolerance': 12}
        if 'intersection_tolerance' not in r['network']:
            r['network']['intersection_tolerance'] = 12
        if 'osmnx_retain_all' not in r['network']:
            r['network']['osmnx_retain_all'] = False
        if r['network'].get('openstreetmap_query') is None:
            r['network']['openstreetmap_query'] = _resolve_openstreetmap_query(
                r['network'],
            )
        if 'buffered_region' not in r['network']:
            r['network']['buffered_region'] = True
        if 'polygon_iteration' not in r['network']:
            r['network']['polygon_iteration'] = False
        if 'connection_threshold' not in r['network']:
            r['network']['connection_threshold'] = None
        if (
            'intersections' in r['network']
            and r['network']['intersections'] is not None
        ):
            intersections = os.path.splitext(
                os.path.basename(r['network']['intersections']['data']),
            )[0]
            r['intersections_table'] = f'intersections_{intersections}'
        else:
            r['intersections_table'] = (
                f"intersections_osmnx_{r['network']['intersection_tolerance']}m"
            )
        return r

    def _backwards_compatability_parameter_setup(self, r):
        # backwards compatibility with old templates
        if (
            'reporting' in r
            and r['reporting'] is not None
            and 'languages' in r['reporting']
            and r['reporting']['languages'] is not None
        ):
            for language in r['reporting']['languages']:
                if 'context' in r['reporting']['languages'][language]:
                    context = r['reporting']['languages'][language]['context']
                    if 'Levels of Government' in [
                        list(x.keys())[0] for x in context
                    ]:
                        r['reporting']['languages'][language]['context'] = [
                            (
                                {
                                    'Levels of government': x[
                                        'Levels of Government'
                                    ],
                                }
                                if 'Levels of Government' in x.keys()
                                else x
                            )
                            for x in context
                        ]
                        print(
                            f"Configured reporting context ({language}) updated for backwards compatibility with old templates: 'Levels of Government' -> 'Levels of government'",
                        )
        if 'country_gdp' in r and r['country_gdp'] is not None:
            if 'reference' in r['country_gdp']:
                r['country_gdp']['citation'] = r['country_gdp'].pop(
                    'reference',
                    None,
                )
                print(
                    "Configured country_gdp reference parameter updated for backwards compatibility with old templates: 'reference' -> 'citation'",
                )
        if 'custom_destinations' in r and r['custom_destinations'] is not None:
            if 'attribution' in r['custom_destinations']:
                r['custom_destinations']['citation'] = r[
                    'custom_destinations'
                ].pop('attribution', None)
                print(
                    "Configured custom_destinations attribution parameter updated for backwards compatibility with old templates: 'attribution' -> 'citation'",
                )
        if (
            'policy_review' in r
            and r['policy_review'] is not None
            and r['policy_review'].endswith('.xlsx')
        ):
            r['policy_review'] = f"{folder_path}/{r['policy_review']}"
        else:
            # for now, we'll insert the blank template to allow the report to be generated
            r['policy_review'] = (
                f'{folder_path}/process/data/policy_review/gohsc-policy-indicator-checklist.xlsx'
            )
        return r

    def _analysis_has_run(self) -> bool:
        """Return True where analysis has been run for this study region."""
        return 'urban_study_region' in self.tables

    def _run_data_checks(self):
        """Check configured data exists for the specified region."""
        checks = []

        checks.extend(self._check_region_configuration())
        checks.extend(self._check_core_data())
        checks.extend(self._check_gtfs_feeds())
        checks.extend(self._check_optional_data())
        checks.extend(self._check_custom_data())
        checks.extend(self._check_sampling_data())

        return self._format_check_failures(checks)

    def _check_region_configuration(self):
        config = self.config
        boundary = config['study_region_boundary']
        boundary.setdefault('urban_intersection', False)
        urban_intersection = boundary['urban_intersection']
        urban_region = config.get('urban_region')
        uses_urban_covariate = config.get('covariate_data') == 'urban_query'

        if urban_region is not None and (
            urban_intersection or uses_urban_covariate
        ):
            return [self._verify_data(boundary['data'])]

        if urban_intersection:
            message = (
                'Urban region not configured, but required when '
                "'urban_intersection' is set to True"
            )
        elif uses_urban_covariate:
            message = (
                'Urban region not configured, but required when '
                "'covariate_data' set to 'urban_query'"
            )
        else:
            return []

        return [{'data': message, 'exists': False}]

    def _check_core_data(self):
        config = self.config
        boundary_data = config['study_region_boundary']['data']
        checks = [
            self._verify_data(config['OpenStreetMap']['data']),
        ]

        if config['population']['data_type'].startswith('vector'):
            checks.append(self._verify_data(boundary_data))
        else:
            checks.append(
                self._verify_data(
                    config['population']['data'],
                    verify_file_extension='tif',
                ),
            )

        if boundary_data != 'urban_query':
            checks.append(
                self._verify_data(
                    boundary_data,
                    allow_vsi_paths=True,
                ),
            )

        return checks

    def _check_gtfs_feeds(self):
        gtfs = self.config.get('gtfs_feeds')
        if not gtfs or 'folder' not in gtfs:
            return []

        folder = gtfs['folder']
        checks = []

        for feed, settings in gtfs.items():
            if feed == 'folder':
                continue

            feed_name = os.path.splitext(feed)[0]
            checks.append(
                self._verify_data(
                    f'{get_gtfs_folder_path(folder)}/{feed_name}.zip',
                    verify_file_extension='.zip',
                ),
            )
            checks.append(
                {
                    'data': (
                        f"Configured GTFS feed '{feed}' start_date_mmdd "
                        'is not before end_date_mmdd'
                    ),
                    'exists': (
                        settings['start_date_mmdd'] < settings['end_date_mmdd']
                    ),
                },
            )

        return checks

    def _check_optional_data(self):
        config = self.config
        checks = []

        public_open_space = config.get('public_open_space')
        if public_open_space and 'data' in public_open_space:
            checks.append(self._verify_data(public_open_space['data']))

        if config.get('custom_destinations') is not None:
            checks.append(
                self._verify_data(
                    f'{folder_path}/process/data/'
                    f'{config["custom_destinations"]["file"]}',
                ),
            )

        return checks

    def _check_custom_data(self):
        checks = []

        for data_type in ('points_of_interest', 'areas_of_interest'):
            data_config = self.config.get(data_type)
            if not isinstance(data_config, dict):
                continue

            for key, value in data_config.items():
                checks.extend(
                    self._check_custom_data_entries(
                        data_type,
                        key,
                        value,
                    ),
                )

        return checks

    def _check_custom_data_entries(self, data_type, key, value):
        entries = custom_data_entries(value)
        checks = [self._verify_data_dir(entry['data']) for entry in entries]

        if len(entries) > 1:
            checks.append(
                {
                    'data': (
                        f"Consistent 'replace' setting across "
                        f"{data_type}/{key} data entries"
                    ),
                    'exists': self._has_consistent_replacement(
                        entries,
                        context=f'{data_type}/{key}',
                    ),
                },
            )

        return checks

    @staticmethod
    def _has_consistent_replacement(entries, context):
        try:
            custom_data_replace(entries, context=context)
        except ValueError:
            return False
        return True

    def _check_sampling_data(self):
        sampling = self.config.get('sampling', {})
        checks = []

        unpopulated = sampling.get('sample_unpopulated_areas')
        if isinstance(unpopulated, str):
            checks.append(self._verify_data(unpopulated))

        custom_points = sampling.get('custom_sample_points')
        if custom_points is not None:
            checks.append(self._verify_data(custom_points))

        return checks

    def _format_check_failures(self, checks):
        failure_lines = [
            f"\nFalse: {check['data']}".replace(folder_path, '...')
            for check in checks
            if not check['exists']
        ]

        if not failure_lines:
            return None

        return (
            '\nOne or more required resources were not located in the '
            'configured paths; please check your configuration for any '
            'items marked "False":\n' + ''.join(failure_lines) + '\n'
        )

    def _check_crs(self, raise_exception=False):
        """Check the configured coordinate reference system is suitable for analysis."""
        from pyproj import CRS
        from pyproj.aoi import AreaOfInterest
        from pyproj.database import query_utm_crs_info

        crs_srid = self.config['crs_srid']
        _crs = CRS.from_string(crs_srid)
        general_hint = 'If uncertain, a good option can be to configure a UTM zone for the region you are studying.  For example, if your area of interest was the city of Florianópolis in Brazil, you could try searching for "UTM EPSG code for Florianópolis, Brazil".  By searching in this way, you may also find out about commonly used official coordinate reference systems that others would recommend for use in your region of interest'
        if _crs.axis_info[0].unit_name != 'metre':
            utm_hint = ''
            aou = _crs.area_of_use
            if aou is not None and crs_srid not in ['EPSG:4326', 'EPSG:3857']:
                try:
                    utm_results = query_utm_crs_info(
                        datum_name='WGS 84',
                        area_of_interest=AreaOfInterest(
                            west_lon_degree=aou.west,
                            south_lat_degree=aou.south,
                            east_lon_degree=aou.east,
                            north_lat_degree=aou.north,
                        ),
                    )
                    if utm_results:
                        utm_hint = f' A suitable alternative may be {utm_results[0].auth_name}:{utm_results[0].code} ({utm_results[0].name}). {general_hint}.'
                except Exception:
                    pass
            elif crs_srid == 'EPSG:4326':
                utm_hint = f'Note: EPSG:4326 is a geographic coordinate reference system that uses degrees as its unit of measurement and is not suitable for analysis {general_hint}.'
            else:
                utm_hint = f"Note: The configured coordinate reference system ({crs_srid}) does not use metres as its unit of measurement and is not suitable for analysis. {general_hint}"

            crs_warning = f'The configured coordinate reference system ({crs_srid}) does not use metres as its unit of measurement (unit: {_crs.axis_info[0].unit_name}). A projected coordinate reference system with units in metres is required. {utm_hint}.'
            if raise_exception:
                raise Exception(crs_warning)
            else:
                return (_crs, crs_warning)
        elif crs_srid == 'EPSG:3857':
            crs_warning = f'Note: While EPSG:3857 is a projected coordinate reference system that uses metres as its unit of measurement, it is not suitable for spatial analysis of most cities or regions due to progressively larger distortions for locations further from the equator. {general_hint}.'
            if raise_exception:
                raise Exception(crs_warning)
            else:
                return (_crs, crs_warning)
        return _crs

    def analysis(self):
        """Run analysis for this study region."""
        from analysis import analysis as run_analysis

        run_analysis(self)

    def generate(self):
        """Generate analysis outputs for this study region."""
        from generate import generate as generate_resources

        generate_resources(self)

    def export_dashboard(
        self,
        outdir=None,
        scales=None,
        layers=True,
        kind=None,
    ):
        """Export indicator dashboard layers, vocabulary and statistics.

        Writes newline-delimited GeoJSON for each aggregation scale (the
        inputs for a PMTiles vector tile build), along with the
        manifest.json, indicators.json and stats.json files an indicator
        dashboard reads.  Optional presentation settings are taken from
        this region's 'dashboard' configuration block, if provided.  'kind'
        is 'general' (every configured indicator) or 'composite' (one
        composite index as a dashboard of its own), by default the
        configured dashboard type.  For example:
         r.export_dashboard()
         r.export_dashboard(scales=['grid'], layers=False)
         r.export_dashboard(kind='general')
        """
        try:
            from subprocesses._export_dashboard import export
        except ImportError:
            from _export_dashboard import export

        return export(
            self,
            outdir=outdir,
            only_scales=scales,
            layers=layers,
            kind=kind,
        )

    def link_indicators(self):
        """Link this region's externally prepared area indicators.

        Links the indicators configured in the region's 'linkage_indicators'
        block -- pre-aggregated values for areas such as grid cells, blocks
        or lots, prepared outside GHSCI -- onto the matching summary tables,
        summarises them for other areas, and brings them down to sample
        points for use in composite indices.  This runs during aggregation;
        call it again after the linked data or configuration changes.  For
        example:
         r.link_indicators()
        """
        try:
            from subprocesses._linkage_indicators import link_indicators
        except ImportError:
            from _linkage_indicators import link_indicators

        return link_indicators(self)

    def walkability_variants(self, write=True):
        """Compute walkability at configured distances, and heat variants.

        Configured by the region's 'walkability_variants' block: the daily
        living score and walkability index at each distance, and variants
        adjusting walkability for heat measures (additively, or by
        attenuation).  This runs during aggregation; call it again, then
        r.composite_index(), after changing the configuration.  For example:
         r.walkability_variants()
        """
        try:
            from subprocesses._walkability_variants import compute
        except ImportError:
            from _walkability_variants import compute

        return compute(self, write=write)

    def composite_index(self, goalposts=None, write=True):
        """Compute this region's configured composite indices.

        Scores each sample point on the indices defined in the region's
        'composite_indices' configuration block (e.g. an urban liveability
        index, using the Adjusted Mazziotta-Pareto Index), saves the scores,
        and averages them to the grid, custom areas and city.  This runs at
        the end of analysis; call it again to recompute after changing the
        configuration, without re-running analysis.  The parameters used are
        written beside the region's outputs; supply such a file as goalposts
        to score against the same goalposts, e.g. for another timepoint.  For
        example:
         r.composite_index()
         r.composite_index(goalposts='..._composite_uli_parameters.yml')
        """
        try:
            from subprocesses._composite_index import compute
        except ImportError:
            from _composite_index import compute

        return compute(self, goalposts=goalposts, write=write)

    def compare(self, reference, save=False):
        """Compare analysis outputs for this study region with those of another.

        'self' is treated as the comparison/intervention region (b); the supplied
        'comparison' argument is the reference region (a) shown first in results.
        """
        from compare import compare as compare_resources

        result = compare_resources(a=reference, b=self, save=save)
        return result

    def compare_longitudinal(self, comparisons, labels=None, reference=None):
        """Compare this study region with other timepoints of the same city.

        Takes one or more codenames, configuration paths or Region objects
        representing the same city analysed at other time points, and returns a
        longitudinal Series (ordered by year) supporting grid/area panel
        assembly, change metrics, equity summaries and longitudinal reporting.
        For example:
         s = r.compare_longitudinal(['AU_Melbourne_2016', 'AU_Melbourne_2021'])
         s.equity_summary()
         s.generate_report()
        """
        try:
            from subprocesses.longitudinal import compare_longitudinal
        except ImportError:
            from longitudinal import compare_longitudinal

        if isinstance(comparisons, (str, Region)):
            comparisons = [comparisons]
        return compare_longitudinal(
            [self] + list(comparisons),
            labels=labels,
            reference=reference,
        )

    def indicator_summary(
        self,
        scales='region',
        by=None,
        variables=None,
        max_columns=12,
        decimals=None,
        labels=None,
        include_region=True,
        markdown=False,
        save=False,
        display=True,
    ):
        """Summarise indicators as a tidy table with plain-language labels.

        Rows are output variables described using the data dictionary and
        grouped by category; columns are this region's summary, followed by
        each area of any additional scales requested.  Scales may be named
        by alias ('region', 'grid', 'sample points'), by custom aggregation
        name, or by table name; the region summary heads the columns
        unless include_region is False.  Set markdown=True to return
        markdown, and save=True (or a path) to write the result.  For
        example:
        r.indicator_summary()
        r.indicator_summary('region', ['suburbs', 'meshblocks'])
        r.indicator_summary('suburbs', markdown=True, save=True)
        """
        from indicator_summary import indicator_summary as summarise

        return summarise(
            self,
            scales=scales,
            by=by,
            variables=variables,
            max_columns=max_columns,
            decimals=decimals,
            labels=labels,
            include_region=include_region,
            markdown=markdown,
            save=save,
            display=display,
        )

    def drop(self, table=''):
        """Attempt to drop results for this study region.  A specific table to drop may be given as an argument, and if no argument is provided an attempt will be made to drop this study region's database."""
        if table == '':
            from _drop_study_region_database import (
                drop_study_region_database as drop_resources,
            )

            drop_resources(self)
        else:
            with self.engine.begin() as connection:
                try:
                    print(f'Dropping table "{table}"...')
                    connection.execute(
                        text(f"""DROP TABLE IF EXISTS "{table}";"""),
                    )
                except Exception as e:
                    print(f'Error: {e}')

    def dump(self, path=None):
        """Back up this study region's database to a portable dump file.

        The dump (by default in process/data/_database_backups) can be
        restored here or on another computer with ghsci.restore(path), and
        survives the PostGIS container being re-created.  For example:
         r.dump()
         r.dump('data/_database_backups')
        """
        try:
            from subprocesses._database_backup import dump_database
        except ImportError:
            from _database_backup import dump_database

        return dump_database(self, path=path)

    def generate_report(
        self,
        language: str = 'English',
        report: str = 'indicators',
        template=None,
        validate_language=True,
    ):
        """Generate a report for this study region."""
        from _utils import generate_report_for_language
        from policy_report import generate_policy_report
        from subprocesses.analysis_report import PDF_Analysis_Report

        tables = self.get_tables()
        if (
            template is None or 'spatial' in template
        ) and 'indicators_region' not in tables:
            print(
                'Indicator results could not be located.  Please ensure analysis has been completed for this study region before proceeding.',
            )
            return None

        if report == 'indicators':
            # self.config[
            #     'reporting'
            # ] = check_and_update_reporting_configuration(self.config)
            generate_report_for_language(
                self,
                language=language,
                template=template,
                validate_language=validate_language,
            )
        if report == 'analysis':
            analysis_report = PDF_Analysis_Report(self.config, settings)
            analysis_report.generate_analysis_report()

    def _create_database(self):
        """Create database for this study region."""
        from _00_create_database import create_database

        create_database(self.yaml)
        return f"Database {self.config['db']} created."

    def _create_study_region(self):
        """Create study region boundaries for this study region."""
        from _01_create_study_region import create_study_region

        create_study_region(self.yaml)
        return 'Study region boundaries created.'

    def _create_osm_resources(self):
        """Create OSM resources for this study region."""
        from _02_create_osm_resources import create_osm_resources

        create_osm_resources(self.yaml)
        return 'OSM resources created.'

    def _create_network_resources(self):
        """Create network resources for this study region."""
        from _03_create_network_resources import create_network_resources

        create_network_resources(self.yaml)
        return 'Network resources created.'

    def _create_population_grid(self):
        """Create population grid for this study region."""
        from _04_create_population_grid import create_population_grid

        create_population_grid(self.yaml)
        return 'Population grid created.'

    def _create_destinations(self):
        """Compile destinations for this study region."""
        from _05_compile_destinations import compile_destinations

        compile_destinations(self.yaml)
        return 'Destinations compiled.'

    def _create_open_space_areas(self):
        """Create open space areas for this study region."""
        from _06_open_space_areas_setup import open_space_areas_setup

        open_space_areas_setup(self.yaml)
        return 'Open space areas created.'

    def _create_neighbourhoods(self):
        """Create neighbourhood relations between nodes for this study region."""
        from _07_locate_origins_destinations import nearest_node_locations

        nearest_node_locations(self.yaml)
        return 'Neighbourhoods created.'

    def _create_destination_summary_tables(self):
        """Create destination summary tables for this study region."""
        from _08_destination_summary import destination_summary

        destination_summary(self.yaml)
        return 'Destination summary tables created.'

    def _link_urban_covariates(self):
        """Link urban covariates to nodes for this study region."""
        from _09_urban_covariates import link_urban_covariates

        link_urban_covariates(self.yaml)
        return 'Urban covariates linked.'

    def _gtfs_analysis(self):
        """Run GTFS analysis for this study region."""
        from _10_gtfs_analysis import gtfs_analysis

        gtfs_analysis(self.yaml)
        return 'GTFS analysis completed.'

    def _neighbourhood_analysis(self):
        """Run neighbourhood analysis for this study region."""
        from _11_neighbourhood_analysis import neighbourhood_analysis

        neighbourhood_analysis(self.yaml)
        return 'Neighbourhood analysis completed.'

    def _area_analysis(self):
        """Aggregate area level and overall city indicators for this study region."""
        from _12_aggregation import aggregate_study_region_indicators

        aggregate_study_region_indicators(self.yaml)
        return 'Area analysis completed.'

    def _get_population_denominator(self):
        """Return population denominator for this study region."""
        if ('vector_population_data_field' in self.config['population']) and (
            self.config['population']['population_denominator'].lower()
            == self.config['population'][
                'vector_population_data_field'
            ].lower()
        ):
            return 'pop_est'
        else:
            return self.config['population']['population_denominator']

    def get_adbc_uri(self):
        """Return ADBC connection URI for the study region database."""
        return f"postgresql://{settings['sql']['db_user']}:{settings['sql']['db_pwd']}@{settings['sql']['db_host']}/{self.config['db']}"

    def get_engine(self):
        """Given configuration details, create a database engine."""
        engine = create_engine(
            self.adbc_uri,
            future=True,
            pool_pre_ping=True,
            connect_args={
                'keepalives': 1,
                'keepalives_idle': 30,
                'keepalives_interval': 10,
                'keepalives_count': 5,
            },
        )
        return engine

    def get_tables(self) -> list:
        """Given configuration details, create a database engine."""
        try:
            db_contents = inspect(self.engine)
            tables = db_contents.get_table_names()
        except Exception as e:
            tables = []
        return tables

    def get_gdf(
        self,
        sql: str,
        geom_col='geom',
        crs=None,
        index_col=None,
        coerce_float=True,
        parse_dates=None,
        params=None,
        chunksize=None,
    ) -> gpd.GeoDataFrame:
        """Return a postgis database layer or sql query as a geodataframe."""
        try:
            with self.engine.begin() as connection:
                geo_data = gpd.read_postgis(
                    sql,
                    connection,
                    geom_col=geom_col,
                    crs=crs,
                    index_col=index_col,
                    coerce_float=coerce_float,
                    parse_dates=parse_dates,
                    params=params,
                    chunksize=chunksize,
                )
        except Exception as e:
            # Return None, as callers test for this; but report why, otherwise
            # the cause only surfaces later as a confusing downstream error
            print(f'Warning: could not retrieve geodataframe for {sql}: {e}')
            geo_data = None
        return geo_data

    def get_df(
        self,
        sql: str,
        index_col=None,
        columns=None,
        chunksize=None,
        exclude=None,
    ) -> pd.DataFrame:
        """Return a PostGIS table or SQL query as a DataFrame with pyarrow backend."""
        try:
            if columns is not None and not sql.strip().lower().startswith(
                'select',
            ):
                sql = f'SELECT {", ".join(columns)} FROM {sql}'

            with adbc_pg.connect(self.adbc_uri) as adbc_conn:
                df = pd.read_sql(
                    sql,
                    adbc_conn,
                    index_col=index_col,
                    chunksize=chunksize,
                    dtype_backend='pyarrow',
                )

            # Always exclude geom / geometry, plus any user‑specified columns
            exclude_set = set(exclude or [])
            exclude_set.update({'geom', 'geometry'})
            df = df[[c for c in df.columns if c not in exclude_set]]

            dropped_opaque = []

            for col in list(df.columns):
                dtype = df[col].dtype
                if not isinstance(dtype, pd.ArrowDtype):
                    continue

                pa_type = dtype.pyarrow_dtype
                type_str = str(pa_type)

                # Handle opaque PostgreSQL numeric
                if 'opaque' in type_str and 'type_name=numeric' in type_str:
                    # 1. Underlying Arrow array -> Python values
                    arrow_arr = df[col].array._pa_array
                    py_vals = arrow_arr.to_pylist()

                    # 2. Convert to numeric via pandas (handles str, Decimal, etc.)
                    s_num = pd.to_numeric(pd.Series(py_vals), errors='coerce')

                    # 3. Decide if integer (ignoring NaNs)
                    s_nonnull = s_num.dropna()
                    is_integer = (s_nonnull == s_nonnull.astype('int64')).all()

                    # 4. Build Arrow array from numeric values (not original strings)
                    if is_integer:
                        vals_for_arrow = s_num.astype(
                            'Int64',
                        )  # nullable int, still Python ints under the hood
                        pa_arr = pa.array(
                            vals_for_arrow.tolist(),
                            type=pa.int64(),
                        )
                        df[col] = pd.Series(
                            pa_arr,
                            dtype='int64[pyarrow]',
                            index=df.index,
                        )
                    else:
                        vals_for_arrow = s_num.astype('float64')
                        pa_arr = pa.array(
                            vals_for_arrow.tolist(),
                            type=pa.float64(),
                        )
                        df[col] = pd.Series(
                            pa_arr,
                            dtype='float64[pyarrow]',
                            index=df.index,
                        )

                    continue

                # Drop any other opaque types and warn
                if 'opaque' in type_str:
                    dropped_opaque.append(col)
                    df = df.drop(columns=[col])

            if dropped_opaque:
                warnings.warn(
                    f"Dropped opaque columns that cannot be handled by pandas: "
                    f"{', '.join(dropped_opaque)}",
                    UserWarning,
                )
        except Exception as e:
            print(
                f"Note: Attempt to retrieve SQL ({sql}) was not successful (returning None). Error:\n{e}",
            )
            df = None

        return df

    def get_centroid(
        self,
        table='urban_study_region',
        geom_col='geom',
    ) -> tuple:
        """Return the centroid of a postgis database layer or sql query."""
        query = f"""SELECT ST_Y(geom), ST_X(geom) FROM (SELECT ST_Transform(ST_Centroid(geom),4326) geom FROM {table}) t;"""
        try:
            with self.engine.begin() as connection:
                centroid = tuple(connection.execute(text(query)).fetchall()[0])
        except Exception as e:
            print(
                f"Note: Attempt to retrieve centroid for table '{table}' was not successful (returning None). Error:\n{e}",
            )
            centroid = None
        return centroid

    def add_nearest_node_associations(
        self,
        table: str,
        geom_col: str = 'geom',
    ) -> None:
        """Add nearest-edge node associations to a table.

        Adds n1, n2, n1_distance, n2_distance, edge_ogc_fid, match_point_distance,
        and match_point_geom by snapping each row to its nearest edge.

        Skips processing if the columns already exist in the table.
        Rows are matched via ctid so no primary-key knowledge is required.
        """
        check_sql = text(
            """
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name   = :table
              AND column_name  = 'match_point_distance'
            """,
        )
        with self.engine.begin() as connection:
            already_exists = connection.execute(
                check_sql,
                {'table': table},
            ).scalar()
        if already_exists:
            return
        sql = f"""
    ALTER TABLE {table}
        ADD COLUMN IF NOT EXISTS n1 bigint,
        ADD COLUMN IF NOT EXISTS n2 bigint,
        ADD COLUMN IF NOT EXISTS n1_distance integer,
        ADD COLUMN IF NOT EXISTS n2_distance integer,
        ADD COLUMN IF NOT EXISTS edge_ogc_fid integer,
        ADD COLUMN IF NOT EXISTS match_point_distance integer,
        ADD COLUMN IF NOT EXISTS match_point_geom geometry;
    UPDATE {table} t
    SET n1                   = x.n1,
        n2                   = x.n2,
        n1_distance          = ST_Length(ST_LineSubstring(x.edge_geom,
                                 LEAST(   ST_LineLocatePoint(x.edge_geom, x.n1_geom),
                                          ST_LineLocatePoint(x.edge_geom, x.match_pt)),
                                 GREATEST(ST_LineLocatePoint(x.edge_geom, x.n1_geom),
                                          ST_LineLocatePoint(x.edge_geom, x.match_pt))))::int,
        n2_distance          = ST_Length(ST_LineSubstring(x.edge_geom,
                                 LEAST(   ST_LineLocatePoint(x.edge_geom, x.n2_geom),
                                          ST_LineLocatePoint(x.edge_geom, x.match_pt)),
                                 GREATEST(ST_LineLocatePoint(x.edge_geom, x.n2_geom),
                                          ST_LineLocatePoint(x.edge_geom, x.match_pt))))::int,
        edge_ogc_fid         = x.edge_ogc_fid,
        match_point_distance = ST_Distance(t.{geom_col}, x.match_pt)::int,
        match_point_geom     = x.match_pt
    FROM (
        SELECT t2.ctid,
               e."from"                               AS n1,
               e."to"                                 AS n2,
               n1_node.geom                           AS n1_geom,
               n2_node.geom                           AS n2_geom,
               e.geom                                 AS edge_geom,
               e.ogc_fid                              AS edge_ogc_fid,
               ST_ClosestPoint(e.geom, t2.{geom_col}) AS match_pt
        FROM {table} t2
        CROSS JOIN LATERAL (
            SELECT e.ogc_fid, e."from", e."to", e.geom
            FROM edges e
            ORDER BY e.geom <-> t2.{geom_col}
            LIMIT 1
        ) e
        LEFT JOIN nodes n1_node ON e."from" = n1_node.osmid
        LEFT JOIN nodes n2_node ON e."to"   = n2_node.osmid
    ) x
    WHERE t.ctid = x.ctid;
    CREATE INDEX IF NOT EXISTS {table}_n1_idx ON {table} (n1);
    CREATE INDEX IF NOT EXISTS {table}_n2_idx ON {table} (n2);
    CREATE INDEX IF NOT EXISTS {table}_edge_ogc_fid_idx ON {table} (edge_ogc_fid);
    """
        with self.engine.begin() as connection:
            connection.execute(text(sql))

    def get_bbox(
        self,
        srid=4326,
        geom_col='geom',
    ):
        """Return study region bounding box."""
        if self.config['buffered_urban_study_region'] in self.tables:
            sql = f"""
                SELECT
                ST_Xmax(g) xmax,
                ST_Ymin(g) ymin,
                ST_Xmin(g) xmin,
                ST_Ymax(g) ymax
                FROM (
                SELECT
                    ST_Transform({geom_col}, {srid}) g
                FROM {self.config['buffered_urban_study_region']}
                ) t;
            """
            with self.engine.begin() as connection:
                result = connection.execute(text(sql)).all()
            # The buffered study region table may exist while being empty if a
            # previous analysis did not complete.  This is treated as though it
            # had not yet been created, so that the region can still be loaded
            # (for example, in order to be inspected or dropped).
            bbox = result[0]._asdict() if len(result) > 0 else None
        else:
            bbox = None
        return bbox

    def get_bbox_string(self, srid=None) -> str:
        """Return the buffered study region bounds as an ogr2ogr '-spat' string.

        ogr2ogr takes a spatial filter as 'xmin ymin xmax ymax'.  The
        coordinates are returned in the study region's own coordinate
        reference system by default, matching the '-spat_srs' that callers
        pass alongside this.  The configured 'crs_srid' carries an authority
        prefix (e.g. 'EPSG:5635'), which ST_Transform does not accept, so the
        numeric code is used for the transformation.

        Returns None where the buffered study region has not yet been created,
        so that a caller restricting an import to it can report that rather
        than composing a query around the word 'None'.
        """
        if srid is None:
            srid = self.config['crs_srid']
        bbox = self.get_bbox(srid=str(srid).split(':')[-1])
        if bbox is None:
            return None
        return f"{bbox['xmin']} {bbox['ymin']} {bbox['xmax']} {bbox['ymax']}"

    def get_geojson(
        self,
        table='urban_study_region',
        geom_col='geom',
        include_columns=None,
    ) -> dict:
        """Return a postgis database layer or sql query as a geojson dictionary."""
        columns_query = """
            SELECT column_name
              FROM information_schema.columns
             WHERE table_schema ='public'
               AND table_name   ='{}';
        """
        geojson_query = """
        SELECT json_build_object(
            'type', 'FeatureCollection',
            'features', json_agg(ST_AsGeoJSON(t.*)::json)
            )
        FROM ({}) as t;
        """
        try:
            with self.engine.begin() as connection:
                columns = connection.execute(
                    text(columns_query.format(table)),
                ).fetchall()
                non_geom_columns = ','.join(
                    [
                        f'"{x[0]}"'
                        for x in columns
                        if x[0] not in ['db', geom_col]
                    ],
                )
                if include_columns is not None:
                    non_geom_columns = ','.join(
                        [f'"{x}"' for x in include_columns],
                    )
                if non_geom_columns != '':
                    non_geom_columns = non_geom_columns + ','
                sql = f"""
                    SELECT
                        {non_geom_columns}
                        ST_ForcePolygonCCW(ST_Transform(ST_SimplifyPreserveTopology({geom_col},0.1),4326)) as {geom_col}
                    FROM {table}"""
                geojson = connection.execute(
                    text(geojson_query.format(sql)),
                ).fetchone()[0]
                # print(geojson_query.format(sql))
        except Exception as e:
            print(e)
            geojson = None
        return geojson

    def ogr_to_db(
        self,
        source: str,
        layer: str,
        query: str = '',
        promote_to_multi: bool = False,
        source_crs: str = None,
    ):
        """Read spatial data with ogr2ogr and save to Postgis database (GeoParquet sources are loaded via GeoPandas, as the GDAL build may lack the Parquet driver)."""
        import subprocess as sp

        if source.count(':') == 1:
            # appears to be using optional query syntax as could be used for a geopackage
            # The layer is appended to, rather than replacing, any query the
            # caller supplied: a caller restricting an import to the study
            # region passes '-spat', and silently dropping it would import the
            # whole of the source data instead.  ogr2ogr takes the layer as a
            # trailing positional argument, so it is appended last.
            parts = source.split(':')
            source = parts[0].strip()
            query = f'{query} {parts[1].strip()}'.strip()
            del parts

        if '-where ' in source:
            # appears to be using optional query syntax as could be used for a postgis layer
            parts = source.split('-where ')
            source = parts[0].strip()
            query = f'{query} -where {parts[1].strip()}'.strip()
            del parts

        if source.lower().endswith(('.parquet', '.geoparquet')):
            return self._geoparquet_to_db(
                source=source,
                layer=layer,
                query=query,
                promote_to_multi=promote_to_multi,
            )

        crs_srid = self.config['crs_srid']
        db = self.config['db']
        db_host = self.config['db_host']
        db_port = self.config['db_port']
        db_user = self.config['db_user']
        db_pwd = self.config['db_pwd']
        if source_crs is not None:
            # Some spatial data files may require clarification of the source coordinate reference system
            # If this is required, source_crs can be defined, e.g. 'EPSG:4326' in the case of a WGS84 source
            s_srs = f'-s_srs {source_crs}'
        else:
            s_srs = ''
        if promote_to_multi:
            multi = '-nlt PROMOTE_TO_MULTI'
        else:
            multi = ''
        if '.zip' in source:
            # allow for GDAL Virtual File Systems
            # https://gdal.org/en/stable/user/virtual_file_systems.html
            zip_segments = source.split('.zip')
            if len(zip_segments) > 2:
                # zip(s) within a zip: chain the /vsizip/{...} syntax
                vsi = f'{zip_segments[0]}.zip'
                for segment in zip_segments[1:-1]:
                    vsi = f'/vsizip/{{{vsi}}}{segment}.zip'
                if zip_segments[-1]:
                    source = f'/vsizip/{{{vsi}}}{zip_segments[-1]}'
                else:
                    source = vsi
            else:
                source = f'/vsizip//{source}'
        command = f' ogr2ogr -overwrite -progress -f "PostgreSQL" PG:"host={db_host} port={db_port} dbname={db} user={db_user} password={db_pwd}" "{source}" -lco geometry_name="geom" -lco precision=NO  -t_srs {crs_srid} {s_srs} -nln "{layer}" {multi} {query}'
        failure = sp.run(command, shell=True)
        print(failure)
        # Check returncode: 0 = success, non-zero = failure
        if failure.returncode != 0:
            error_message = (
                failure.stderr if failure.stderr else 'Unknown error'
            )
            sys.exit(
                f"Error reading in data for {layer} '{source}': {error_message}\n\nPlease check the data source, format, and configuration.",
            )
        else:
            return failure

    def _geoparquet_to_db(
        self,
        source: str,
        layer: str,
        query: str = '',
        promote_to_multi: bool = False,
    ):
        """Load a GeoParquet file to the PostGIS database using GeoPandas.

        Supports the ogr2ogr-style arguments used by ogr_to_db callers,
        applied after loading: an optional '-where <condition>' attribute
        filter (evaluated by PostgreSQL, so conditions should use SQL
        compatible with both OGR SQL and PostgreSQL, e.g. "code IN ('1','2')"),
        '-spat <xmin> <ymin> <xmax> <ymax>' bounding box restriction (in the
        study region CRS), and '-lco FID=<name>' to add a serial feature id.
        """
        import re

        import geopandas as gpd

        where = None
        if '-where ' in query:
            where = query.split('-where ', 1)[1].strip()
            if where[:1] in ('"', "'") and where.endswith(where[:1]):
                where = where[1:-1]
        spat = re.search(r'-spat\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)', query)
        fid = re.search(r'-lco\s+FID=(\w+)', query, flags=re.IGNORECASE)
        print(f'GeoParquet load of {layer} from {source} (GeoPandas)...')
        gdf = gpd.read_parquet(source)
        gdf = gdf.to_crs(self.config['crs_srid'])
        gdf = gdf.rename_geometry('geom')
        gdf.to_postgis(
            layer,
            self.engine,
            if_exists='replace',
            index=False,
            chunksize=10000,
        )
        srid = int(str(self.config['crs_srid']).split(':')[-1])
        sql = [f'CREATE INDEX ON {layer} USING GIST (geom);']
        if spat is not None:
            xmin, ymin, xmax, ymax = spat.groups()
            sql.append(
                f"""DELETE FROM {layer}
                    WHERE NOT (geom && ST_MakeEnvelope({xmin}, {ymin}, {xmax}, {ymax}, {srid}));""",
            )
        if where is not None:
            sql.append(f'DELETE FROM {layer} WHERE ({where}) IS NOT TRUE;')
        if promote_to_multi:
            sql.append(
                f'ALTER TABLE {layer} ALTER COLUMN geom TYPE geometry USING ST_Multi(geom);',
            )
        if fid is not None:
            sql.append(
                f'ALTER TABLE {layer} ADD COLUMN IF NOT EXISTS {fid.group(1)} SERIAL;',
            )
        with self.engine.begin() as connection:
            for statement in sql:
                connection.execute(text(statement))

    def raster_to_db(
        self,
        raster: str,
        config: dict,
        field: str,
        to_vector: bool = True,
        reference_grid=False,
    ):
        """Read raster data save to Postgis database, optionally adding and indexing a unique grid_id variable for use as a reference grid for analysis.

        'config' is the configuration of the raster data source itself,
        not the region configuration; for the population grid it is
        r.config['population'], hence e.g. config['resolution'].
        """
        import subprocess as sp

        from _utils import check_raster_resolution, reproject_raster
        from osgeo import gdal

        # disable noisy GDAL logging
        # gdal.SetConfigOption('CPL_LOG', 'NUL')  # Windows
        gdal.SetConfigOption('CPL_LOG', '/dev/null')  # Linux/MacOS
        gdal.UseExceptions()
        print('Extracting raster data...')
        raster_grid = self.config['population_grid']
        raster_stub = (
            f'{self.config["region_dir"]}/{raster_grid}_{self.codename}'
        )
        # construct virtual raster table
        vrt = f'{config["data"]}/{raster_grid}_{config["crs_srid"]}.vrt'
        raster_clipped = f'{raster_stub}_{config["crs_srid"]}.tif'
        raster_projected = f'{raster_stub}_{self.config["crs"]["srid"]}.tif'
        print(f'{raster} dataset...', end='', flush=True)
        if not os.path.isfile(vrt):
            tif_folder = f'{config["data"]}'
            tif_files = [
                os.path.join(tif_folder, file)
                for file in os.listdir(tif_folder)
                if os.path.splitext(file)[-1] == '.tif'
            ]
            gdal.BuildVRT(vrt, tif_files)
            print(f'{raster} has now been indexed ({vrt}).')
        else:
            print(f'{raster}  has already been indexed ({vrt}).')
        print(f'\n{raster} data clipped to region...', end='', flush=True)
        if not os.path.isfile(raster_clipped):
            # extract study region boundary in projection of tiles
            clipping_query = f'SELECT geom FROM {self.config["buffered_urban_study_region"]}'
            clipping = self.get_gdf(
                text(clipping_query),
                geom_col='geom',
            ).to_crs(config['crs_srid'])
            # get clipping boundary values in required order for gdal translate
            bbox = list(
                clipping.bounds[['minx', 'maxy', 'maxx', 'miny']].values[0],
            )
            gdal.Translate(raster_clipped, vrt, projWin=bbox)
            print(f'{raster} has now been created ({raster_clipped}).')
        else:
            print(f'{raster} has already been created ({raster_clipped}).')
        print(f'\n{raster} projected for region...', end='', flush=True)
        resolution = _configured_resolution(config.get('resolution'))
        if not os.path.isfile(raster_projected):
            # reproject and save the re-projected clipped raster,
            # preserving the configured cell size (e.g. '100m') so that a
            # grid described as 100 m really is 100 m in the project
            # coordinate reference system, rather than whatever cell size
            # falls out of preserving the source pixel count
            reproject_raster(
                inpath=raster_clipped,
                outpath=raster_projected,
                new_crs=self.config['crs']['srid'],
                resolution=resolution,
                target_aligned=reference_grid and self._stable_grid_ids(),
            )
            print(f'  has now been created ({raster_projected}).')
        else:
            print(f'  has already been created ({raster_projected}).')
            check_raster_resolution(raster_projected, resolution, raster_grid)
        if raster_grid not in self.tables:
            print(
                f'\nImport grid {raster_grid} to database... ',
                end='',
                flush=True,
            )
            # import raster to postgis and vectorise, as per http://www.brianmcgill.org/postgis_zonal.pdf
            if to_vector:
                command = (
                    f'raster2pgsql -d -s {self.config["crs"]["srid"]} -I -Y '
                    f"-N {config['raster_nodata']} "
                    f'-t  1x1 {raster_projected} {raster_grid} '
                    f'| PGPASSWORD={self.config["db_pwd"]} psql -U postgres -h {self.config["db_host"]} -d {self.config["db"]} '
                    '>> /dev/null'
                )
                sp.call(command, shell=True)
                # remove empty cells
                with self.engine.begin() as connection:
                    connection.execute(
                        text(
                            f"""DELETE FROM {raster_grid} WHERE (ST_SummaryStats(rast)).sum IS NULL;""",
                        ),
                    )
                # if reference grid add and index grid id
                if reference_grid and self._stable_grid_ids():
                    # grid_id derived from each cell's position on the
                    # target-aligned grid, rather than its load order among
                    # populated cells, so that grids derived from population
                    # data for different years share identifiers
                    queries = [
                        f"""ALTER TABLE {raster_grid} DROP COLUMN rid;""",
                        f"""ALTER TABLE {raster_grid} ADD grid_id bigint;""",
                        f"""
                        UPDATE {raster_grid} SET grid_id =
                            (ROUND(ST_UpperLeftY(rast) / ABS(ST_ScaleY(rast)))::bigint + 1000000) * 10000000
                            + (ROUND(ST_UpperLeftX(rast) / ST_ScaleX(rast))::bigint + 1000000);
                        """,
                        f"""CREATE UNIQUE INDEX {raster_grid}_ix  ON {raster_grid} (grid_id);""",
                    ]
                    for sql in queries:
                        with self.engine.begin() as connection:
                            connection.execute(text(sql))
                elif reference_grid:
                    queries = [
                        f"""ALTER TABLE {raster_grid} DROP COLUMN rid;""",
                        f"""ALTER TABLE {raster_grid} ADD grid_id bigserial;""",
                        f"""CREATE INDEX {raster_grid}_ix  ON {raster_grid} (grid_id);""",
                    ]
                    for sql in queries:
                        with self.engine.begin() as connection:
                            connection.execute(text(sql))
                # add geometry column and calculate statistic
                queries = [
                    f"""ALTER TABLE {raster_grid} ADD COLUMN IF NOT EXISTS geom geometry;""",
                    f"""UPDATE {raster_grid} SET geom = ST_ConvexHull(rast);""",
                    f"""CREATE INDEX {raster_grid}_gix ON {raster_grid} USING GIST(geom);""",
                    f"""ALTER TABLE {raster_grid} ADD COLUMN IF NOT EXISTS {field} int;""",
                    f"""UPDATE {raster_grid} SET {field} = (ST_SummaryStats(rast)).sum;""",
                    f"""ALTER TABLE {raster_grid} DROP COLUMN rast;""",
                ]
                for sql in queries:
                    with self.engine.begin() as connection:
                        connection.execute(text(sql))
            print('Done.')
        else:
            print(f'{raster_grid} has been imported to database.')

    def choropleth(
        self,
        field: str = 'local_walkability',
        layer: str = None,
        save: bool = True,
        **args,
    ):
        """Plot a choropleth map of a specified field in a specified layer, with a custom title and attribution, with optional saving to an html file."""
        from _utils import plot_choropleth_map

        if layer is None:
            layer = self.config['grid_summary']
        tables = self.get_tables()
        if layer not in tables:
            print(
                f"Layer {layer} not found in current list of database tables ({', '.join(tables)}).",
            )
            return None
        else:
            map = plot_choropleth_map(self, field=field, layer=layer, **args)
            if save:
                file = f'{self.config["region_dir"]}/{layer} - {field}.html'
                map.save(file)
                print(
                    f"Choropleth map saved as {self.config['region_dir']}/{layer} - {field}.html.",
                )
            return map

    def to_csv(self, table, file, drop=['geom'], index=False):
        """Write an SQL table or query to a csv file."""
        df = self.get_df(table)
        df = df[[c for c in df.columns if c not in drop]]
        df.to_csv(file, index=index)
        return file

    def evaluate_relative_indicator(
        self,
        indicator_df,
        reference: dict = {
            'local_nh_population_density': {'mean': 11093.1, 'sd': 13637.9},
            'local_nh_intersection_density': {'mean': 98.44, 'sd': 36.96},
            'local_daily_living': {'mean': 1.028, 'sd': 0.915},
        },
        indicator: str = 'walkability',
        comparison_prefix: str = 'all_cities',
        comparison_groups=[],
        verbose=True,
    ):
        """
        Evaluate an indicator relative to specified reference values.

        By default, this evaluates a composite walkability index, relative to defined mean and standard deviation values for the 25-city GHSCIC reference cities, (as also defined in the indicators.yml file).  These values can be customised as required (e.g. to use a different set of reference cities, or to use a different set of variables).

        The default reference input dictionary (ghsci.indicators['report']['walkability']['ghscic_reference']) looks as follows:
        {
            'local_nh_population_density': {'mean': 11093.1, 'sd': 13637.9},
            'local_nh_intersection_density': {'mean': 98.44, 'sd': 36.96},
            'local_daily_living': {'mean': 1.028, 'sd': 0.915},
        }
        This specifies three variables found in the processed grid summary dataset, along with their respective mean and standard values drawn from the 25-city GHSCIC reference cities.

        Because no comparison groups are specified, z-scores are calculated used mean and standard deviation of the 25-city GHSCIC reference cities.

        Because there is more than one variable specified, it is assumed that a composite indicator is to be calculated as the sum of these standardised variables for each row in the data.  By default, this composite indicator is a walkability index relative to "all_cities" (ie. 25 cities study).
        """
        reference_standards = {}
        if isinstance(indicator_df, str):
            tables = self.get_tables()
            if indicator_df in tables:
                df = self.get_df(indicator_df)
            else:
                print(
                    f'Error: {indicator_df} is not a valid table or query. Available tables are {tables}',
                )
                return None
        else:
            df = indicator_df.copy()
        reference_df = None
        comparison_dfs = []
        if len(comparison_groups) > 0:
            # check that comparison groups is a list of DataFrames or GeoDataFrames containing reference variables
            if all(
                [
                    isinstance(x, (pd.DataFrame, gpd.GeoDataFrame))
                    for x in comparison_groups
                ],
            ):
                # check that all comparison groups have the variables specified in the reference dictionary
                for x in comparison_groups:
                    if not all([x in reference for x in reference]):
                        # print warning of which comparison group is missing variables
                        print(
                            f'Warning: comparison group(s) is/are missing variables {set(reference.keys()) - set(x.columns)}.',
                        )
                        return None
                # concatenate indicator_df and comparison groups into a combined reference dataframe
                reference_df = pd.concat([df] + comparison_groups)
            # check that comparison groups is a list of ghsci.Region objects containing reference variables
            elif all(
                [isinstance(x, Region) for x in comparison_groups],
            ) and isinstance(indicator_df, str):
                for x in comparison_groups:
                    x_tables = x.get_tables()
                    if indicator_df in x_tables:
                        comparison_dfs.append(x.get_df(indicator_df))
                    else:
                        print(
                            f'{indicator_df} is not a valid table or query for comparison group {x.codename}. Available tables are: {x_tables}',
                        )
                        return None
                    # check that all comparison groups have the variables specified in the reference dictionary
                    if not all([x in reference for x in reference]):
                        # print warning of which comparison group is missing variables
                        print(
                            f'Warning: comparison group(s) is/are missing variables {set(reference.keys()) - set(x.columns)}.',
                        )
                        return None
                # concatenate indicator_df and comparison groups into a combined reference dataframe
                reference_df = pd.concat([df] + comparison_dfs)
                if verbose:
                    print(
                        '- Comparison groups have been configured and reference values calculated using the mean and standard deviation of the pooled data for each variable.',
                    )
            else:
                print(
                    'Error: comparison groups must be a list of DataFrames or GeoDataFrames, or a list of ghsci.Region objects.',
                )
                return None
        for x in reference:
            if x not in df.columns:
                print(
                    f'Error: {x} is not a variable in the supplied indicator dataframe.',
                )
                return None
            reference_standards[x] = {}
            if reference_df is not None:
                reference_standards[x]['mean'] = reference_df[x].mean()
                reference_standards[x]['sd'] = reference_df[x].std()
            else:
                reference_standards[x]['mean'] = reference[x]['mean']
                reference_standards[x]['sd'] = reference[x]['sd']
            if verbose:
                print(
                    f"- z_{x} calculated as: (observed - {reference_standards[x]['mean']})/{reference_standards[x]['sd']}",
                )
            df[f'z_{x}'] = (
                df[x] - reference_standards[x]['mean']
            ) / reference_standards[x]['sd']
        if len(reference) > 1:
            df[f'{comparison_prefix}_{indicator}'] = sum(
                [df[f'z_{x}'] for x in reference],
            )
            if verbose:
                print(
                    f"- {comparison_prefix}_{indicator} calculated as: sum({[f'z_{x}' for x in reference.keys()]})",
                )
        return df

    def help(self):
        """Provide help on the use of the ghsci.Region class."""
        self.get_methods()

    def get_methods(self):
        """Return a dictionary of methods and their docstrings for a given object."""
        for concept in region_functions:
            print(f"\n{region_functions[concept]['description']}")
            methods = region_functions[concept]['functions']
            for method_name in methods:
                try:
                    if callable(getattr(self, method_name)):
                        args = getattr(self, method_name).__code__.co_varnames[
                            : getattr(self, method_name).__code__.co_argcount
                        ]
                        args = [arg for arg in args if arg != 'self']
                        doc = str(getattr(self, method_name).__doc__)
                        print(
                            f"  \n  {method_name}{str(tuple(args)).replace(',)', ')')}",
                        )
                        print(f'  {doc}')
                except Exception:
                    pass
            print('\n')

    def _check_config_language(self, language, languages):
        """Check configuration for language-specific details."""
        if language not in self.config['reporting']['languages']:
            template = {
                language: {
                    'name': self.config['reporting']['languages']['English'][
                        'name'
                    ],
                    'country': self.config['reporting']['languages'][
                        'English'
                    ]['country'],
                    'summary_policy': languages.query(
                        'name == "summary_policy"',
                    )[language].values[0],
                    'summary_spatial': languages.query(
                        'name == "summary_spatial"',
                    )[language].values[0],
                    'summary_policy_spatial': languages.query(
                        'name == "summary_policy_spatial"',
                    )[language].values[0],
                },
            }
            print(
                f"'{language}' has not yet been configured for this study region.  This requires the addition of specific details, including the name and country of this study region in this language.  The following template will be used to generate a demonstration report now, and may be inserted into the reporting languages section of the configuration file and updated for full support of this {language}; please translate as required using a text editor:\n\n",
            )
            print(
                ' ' * 8
                + yaml.dump(template, indent=4, width=100).replace(
                    '\n',
                    '\n' + ' ' * 8,
                ),
            )
            self.config['reporting']['languages'][language] = template[
                language
            ]
            self.config['reporting'] = get_valid_languages(self.config)

    def get_phrases(
        self,
        language='English',
        reporting_template='policy_spatial',
    ):
        """Prepare dictionary for specific language translation given English phrase."""
        import json

        import babel

        config = self.config
        languages = pd.read_excel(
            config['reporting']['configuration'],
            sheet_name='languages',
        )
        languages.fillna('', inplace=True)
        if language not in languages.columns:
            languages = ', '.join(
                set(sorted(list(languages.columns))) - {'name', 'role'},
            )
            print(
                f"'{language}' is not currently available as a configured language.  Please select from: {languages}.\n\nNew language translations can optionally be made through modification of the languages worksheet in the report configuration file (process/configuration/_report_configuration.xlsx), or requested through a feedback request at https://github.com/global-healthy-liveable-cities/global-indicators/issues/new?assignees=&labels=&projects=&template=feature_request.md&title=\n",
            )
            return None
        phrases = json.loads(languages.set_index('name').to_json())[language]
        self._check_config_language(language=language, languages=languages)
        city_details = config['reporting']
        citations = get_citations(config, language, reporting_template)
        # Compile phrases given language and reporting template
        phrases['city'] = config['name']
        phrases['city_name'] = city_details['languages'][language]['name']
        phrases['country'] = city_details['languages'][language]['country']
        phrases['study_doi'] = 'https://healthysustainablecities.org'
        phrases['summary_policy'] = city_details['languages'][language].get(
            'summary_policy',
            '',
        )
        phrases['summary_spatial'] = city_details['languages'][language].get(
            'summary_spatial',
            '',
        )
        phrases['summary_policy_spatial'] = city_details['languages'][
            language
        ].get(
            'summary_policy_spatial',
            '',
        )
        phrases['year'] = str(config['year'])
        phrases['current_year'] = date[:4]
        phrases['population_caption'] = phrases['population_caption'].format(
            **locals(),
        )
        country_code = config['country_code']
        # set default English country code
        if language == 'English' and country_code not in ['AU', 'GB', 'US']:
            country_code = 'AU'
        phrases['locale'] = f'{phrases["language_code"]}_{country_code}'
        try:
            babel.Locale.parse(phrases['locale'])
        except babel.core.UnknownLocaleError:
            phrases['locale'] = f'{phrases["language_code"]}'
            babel.Locale.parse(phrases['locale'])
        # extract English language variables
        phrases['metadata_author'] = languages.loc[
            languages['name'] == 'title_author',
            'English',
        ].values[0]
        phrases['metadata_title1'] = languages.loc[
            languages['name'] == 'title_series_line1',
            'English',
        ].values[0]
        phrases['metadata_title2'] = languages.loc[
            languages['name'] == 'disclaimer',
            'English',
        ].values[0]
        # restrict to specific language
        languages = languages.loc[
            languages['role'] == 'template',
            ['name', language],
        ]
        phrases['vernacular'] = languages.loc[
            languages['name'] == 'language',
            language,
        ].values[0]
        if city_details['doi'] is not None:
            phrases['city_doi'] = city_details['doi']
        else:
            phrases['city_doi'] = ''
        if (
            reporting_template is not None
            and f'doi_{reporting_template}' in city_details
            and city_details[f'doi_{reporting_template}'] is not None
        ):
            phrases['city_doi'] = city_details[f'doi_{reporting_template}']
        if phrases['city_doi'] == '':
            phrases['city_doi'] = citations.get('series_citation_doi', '')
        for i in range(1, len(city_details['images']) + 1):
            phrases[f'Image {i} file'] = city_details['images'][i]['file']
            phrases[f'Image {i} credit'] = city_details['images'][i]['credit']
        phrases['region_population_citation'] = config['population'][
            'citation'
        ]

        # Combine study region boundary and urban region citations
        boundary_citations = []
        if 'citation' in config['study_region_boundary'] and config[
            'study_region_boundary'
        ]['citation'] not in [None, '']:
            boundary_citations.append(
                config['study_region_boundary']['citation'],
            )
        if (
            config['urban_region'] is not None
            and 'citation' in config['urban_region']
            and config['urban_region']['citation'] not in [None, '']
        ):
            boundary_citations.append(config['urban_region']['citation'])
        phrases['region_urban_region_citation'] = '; '.join(
            boundary_citations,
        )
        phrases['region_OpenStreetMap_citation'] = config['OpenStreetMap'][
            'citation'
        ]
        phrases['GOHSC_executive'] = (
            'Deepti Adlakha, Jonathan Arundel, Geoff Boeing, Eugen Resendiz Bontrud, Ester Cerin, Billie Giles-Corti, Carl Higgs, Vuokko Heikinheimo, Erica Hinckson, Shiqin Liu, Melanie Lowe, Anne Vernez Moudon, Jim Sallis, Deborah Salvo'
        )
        phrases['editor_names'] = (
            'Carl Higgs, Eugen Resendiz, Melanie Lowe and Deborah Salvo'
        )
        # incoporating study citations
        phrases['title_series_line2'] = phrases[reports[reporting_template]]

        # handle city-specific exceptions
        language_exceptions = city_details['exceptions']
        if (language_exceptions is not None) and (
            language in language_exceptions
        ):
            for e in language_exceptions[language]:
                # handle report-specific exceptions within language
                if e == f"{reporting_template}_authors":
                    phrases['author_names'] = language_exceptions[language][e]
                phrases[e] = language_exceptions[language][e]

        for citation in citations:
            if citation != 'citation_doi' or 'citation_doi' not in phrases:
                phrases[citation] = citations[citation].format(**phrases)
        phrases['citation_doi'] = (
            phrases['citation_doi'].format(**phrases).replace('\n', '')
        )
        if config.get('example', False):
            phrases['citation_doi'] = (
                f"{phrases['citation_doi']} (example report)"
            )
        # Conditional draft marking if not flagged as publication ready
        if config['reporting']['publication_ready']:
            phrases['metadata_title2'] = ''
            phrases['disclaimer'] = ''
            phrases['filename_publication_check'] = ''
        else:
            phrases['citation_doi'] = (
                f"{phrases['citation_doi']} ({phrases['DRAFT ONLY header warning']})."
            )
            phrases['title_city'] = (
                f"{phrases['title_city']} ({phrases['DRAFT ONLY header warning']})"
            )
            phrases['filename_publication_check'] = (
                f" ({phrases['DRAFT ONLY header warning']})"
            )
        return phrases

    def get_city_stats(self, language='English', phrases=None):
        """Compile a set of city statistics with comparisons, given a processed geodataframe of city summary statistics and a dictionary of indicators including reference percentiles."""
        if isinstance(language, dict):
            print(
                'A dictionary data structure has been supplied for the language parameter.  It will be assumed that this is a collection of formatted phrases.',
            )
            phrases = language
        if phrases is None:
            phrases = self.get_phrases(language)
        if self.config['city_summary'] in self.get_tables():
            gdf_city = self.get_gdf(self.config['city_summary'])
        else:
            print(
                '\nIndicator results for this region do not appear to be located in its database.  Please confirm that analysis has successfully been run and try again.\n\n',
            )
            return None
        city_stats = {}
        city_stats['access'] = gdf_city[
            self.indicators['report']['accessibility'].keys()
        ].transpose()[0]
        city_stats['access'].index = [
            (
                self.indicators['report']['accessibility'][x]['title']
                if city_stats['access'][x] is not None
                else f"{self.indicators['report']['accessibility'][x]['title']} (not evaluated)"
            )
            for x in city_stats['access'].index
        ]
        city_stats['access'] = city_stats['access'].fillna(
            0,
        )  # for display purposes
        city_stats['comparisons'] = {
            self.indicators['report']['accessibility'][x]['title']: (
                self.indicators['report']['accessibility'][x][
                    'ghscic_reference'
                ]
                if 'ghscic_reference'
                in self.indicators['report']['accessibility'][x]
                else {'p25': None, 'p50': None, 'p75': None}
            )
            for x in self.indicators['report']['accessibility']
        }
        city_stats['percentiles'] = {}
        for percentile in ['p25', 'p50', 'p75']:
            city_stats['percentiles'][percentile] = [
                city_stats['comparisons'][x][percentile]
                for x in city_stats['comparisons'].keys()
            ]
        city_stats['access'].index = [
            phrases[x] for x in city_stats['access'].index
        ]
        return city_stats

    def get_indicators(self, return_gdf=False):
        """Return a dictionary of indicators for the region."""
        from _utils import evaluate_threshold_pct

        if self.config['grid_summary'] in self.get_tables():
            gdf_grid = self.get_gdf(self.config['grid_summary'])
        else:
            print(
                '\nIndicator results for this region do not appear to be located in its database.  Please confirm that analysis has successfully been run and try again.\n\n',
            )
            return None

        # The below currently relates walkability to specified reference
        # (e.g. the GHSCIC 25 city median, following standardisation using
        # 25-city mean and standard deviation for sub-indicators)
        gdf_grid = self.evaluate_relative_indicator(
            gdf_grid,
            self.indicators['report']['walkability']['ghscic_reference'],
            verbose=False,
        )
        self.indicators['report']['walkability'][
            'walkability_above_median_pct'
        ] = evaluate_threshold_pct(
            gdf_grid,
            'all_cities_walkability',
            '>',
            self.indicators['report']['walkability'][
                'ghscic_walkability_reference'
            ],
        )
        self.indicators['report']['walkability'][
            'walkability_below_median_pct'
        ] = evaluate_threshold_pct(
            gdf_grid,
            'all_cities_walkability',
            '<',
            self.indicators['report']['walkability'][
                'ghscic_walkability_reference'
            ],
        )
        for i in self.indicators['report']['thresholds']:
            self.indicators['report']['thresholds'][i]['pct'] = (
                evaluate_threshold_pct(
                    gdf_grid,
                    self.indicators['report']['thresholds'][i]['field'],
                    self.indicators['report']['thresholds'][i]['relationship'],
                    self.indicators['report']['thresholds'][i]['criteria'],
                )
            )
        self.indicators['region'] = self.get_df('indicators_region')
        if return_gdf:
            return self.indicators, gdf_grid
        else:
            return self.indicators

    def get_metadata(self, format='YAML', return_path=False):
        """Return a dictionary of metadata in YAML or XML format according to the ISO 19139-2 schema."""
        from _utils import generate_metadata

        metadata = generate_metadata(self, settings, format, return_path)
        return metadata

    def get_policy_setting(self, policy_review_xlsx_path: str = None):
        """Return a dictionary of policy settings for the region."""
        from policy_report import get_policy_setting

        if policy_review_xlsx_path is None:
            policy_review_xlsx_path = self.config['policy_review']
        if policy_review_xlsx_path is not None:
            return get_policy_setting(policy_review_xlsx_path)
        else:
            return None

    def get_policy_checklist(
        self,
        policy_review_xlsx_path: str = None,
        scores: bool = False,
    ):
        """Return a dictionary of policy checklist dataframes by domains for the region, optionally as overall scores for presence and quality."""
        from policy_report import (
            get_policy_presence_quality_score_dictionary,
            policy_data_setup,
        )

        if policy_review_xlsx_path is None:
            policy_review_xlsx_path = self.config['policy_review']
        if policy_review_xlsx_path is None:
            return None
        if scores:
            # get the policy presence and quality score dictionary
            return get_policy_presence_quality_score_dictionary(
                policy_review_xlsx_path,
            )
        else:
            return policy_data_setup(
                policy_review_xlsx_path,
            )

    def get_scorecard_statistics(self, export=False):
        """Return a dictionary of scorecard statistics for the region."""
        from policy_report import summarise_policy

        policy_checklist = self.get_policy_checklist()
        policy_indicators = {
            'Metropolitan transport policy with health-focused actions': policy_checklist[
                'Integrated city planning policies for health and sustainability'
            ].loc[
                "Transport policy with health-focused actions (i.e., explicit mention of the word 'health', 'wellbeing' or similar, as a goal or rationale for an action)"
            ],
            'Air pollution policies for transport and land-use planning': policy_checklist[
                'Urban air quality policies'
            ].loc[
                [
                    'Transport policies to limit air pollution',
                    'Land use policies to reduce air pollution exposure',
                ]
            ],
            'Requirements for public transport access to employment and services': policy_checklist[
                'Public transport policies'
            ].loc[
                'Access to employment and services via public transport'
            ],
            'Employment distribution requirements': policy_checklist[
                'Walkability and destination access policies'
            ].loc['Employment distribution'],
            'Parking restrictions to discourage car use': policy_checklist[
                'Walkability and destination access policies'
            ].loc['Parking restrictions to discourage car use'],
            'Minimum public open space access requirements': policy_checklist[
                'Public open space policies'
            ].loc['Public open space access'],
            'Street connectivity requirements': policy_checklist[
                'Walkability and destination access policies'
            ].loc['Street connectivity'],
            'Provision of pedestrian infrastructure and targets for walking participation': policy_checklist[
                'Walkability and destination access policies'
            ].loc[
                [
                    'Pedestrian infrastructure',
                    'Walking participation',
                ]
            ],
            'Provision of cycling infrastructure and targets for cycling participation': policy_checklist[
                'Walkability and destination access policies'
            ].loc[
                [
                    'Cycling infrastructure',
                    'Cycling participation',
                ]
            ],
            'Housing density requirements': policy_checklist[
                'Walkability and destination access policies'
            ].loc['Housing or population density'],
            'Minimum requirements for public transport access and targets for public transport use': policy_checklist[
                'Public transport policies'
            ].loc[
                'Public transport access'
            ],
            'Publicly available information on government expenditure for different transport modes': policy_checklist[
                'Integrated city planning policies for health and sustainability'
            ].loc[
                'Publicly available information on government expenditure for different transport modes'
            ],
        }

        policy_summary = {
            k: summarise_policy(v) for k, v in policy_indicators.items()
        }

        # Replace dictionaries with 'identified': '-' as "Not assessed"
        for key, value in policy_summary.items():
            if isinstance(value, dict) and value.get('identified') == '-':
                policy_summary[key] = 'Not assessed'

        spatial_indicators = self.get_indicators()
        optional_scorecard_context_statistics = self.config['reporting'].get(
            'optional_scorecard_context_statistics',
            {},
        )
        Gini = optional_scorecard_context_statistics.get('Gini', {})
        HDI = optional_scorecard_context_statistics.get('HDI', {})
        GDP = optional_scorecard_context_statistics.get('GDP per capita', {})
        urban_area = optional_scorecard_context_statistics.get(
            'City area (km²)',
            {
                'value': spatial_indicators['region'].loc[0, 'Area (sqkm)'],
                'source': self.config['urban_region']['citation'],
            },
        )
        population = optional_scorecard_context_statistics.get(
            'City population',
            {
                'value': spatial_indicators['region'].loc[
                    0,
                    'Population estimate',
                ],
                'source': '. '.join(
                    self.config['study_region_blurb']['sources'],
                ),
            },
        )
        density = float(population['value']) / urban_area['value']

        scorecard_statistics = {
            'City': self.config['name'],
            'Country': self.config['country'],
            'Global region': self.config['continent'],
            'Gini Index': Gini.get('value', 'Not configured'),
            'Gini source': Gini.get('source', 'Not configured'),
            'HDI Index': HDI.get('value', 'Not configured'),
            'HDI source': HDI.get('source', 'Not configured'),
            'Total urban area (km²)': urban_area.get(
                'value',
                'Not configured',
            ),
            'Total population': population.get('value', 'Not configured'),
            'Total population source': population.get(
                'source',
                'Not configured',
            ),
            'City-wide density (pop/km²)': density,
            'GDP per capita (INT $)': GDP.get('value', 'Not configured'),
            'Population with access to fresh food market or supermarket': spatial_indicators[
                'region'
            ].loc[
                0,
                'pop_pct_access_500m_fresh_food_market_score',
            ],
            'Population with access to regularly running formal public transport (<20 mins)': spatial_indicators[
                'region'
            ].loc[
                0,
                'pop_pct_access_500m_pt_gtfs_freq_20_score',
            ],
            'Population with access to any public open space': spatial_indicators[
                'region'
            ].loc[
                0,
                'pop_pct_access_500m_public_open_space_any_score',
            ],
            'Population living in neighbourhoods above minimum density threshold for WHO physical activity target': spatial_indicators[
                'report'
            ][
                'thresholds'
            ][
                'Mean 1000 m neighbourhood population per km²'
            ][
                'pct'
            ],
            'Population living in neighbourhoods above minimum connectivity threshold for WHO physical activity target': spatial_indicators[
                'report'
            ][
                'thresholds'
            ][
                'Mean 1000 m neighbourhood street intersections per km²'
            ][
                'pct'
            ],
            'Population living in neighbourhoods above the median walkability across the 25 cities*': spatial_indicators[
                'report'
            ][
                'walkability'
            ][
                'walkability_above_median_pct'
            ],
        } | policy_summary
        if export:
            # write the scorecard statistics to a YAML file
            scorecard_statistics_path = f"{self.config['region_dir']}/{self.config['codename']}_scorecard_statistics.yml"

            # Create output preserving order and proper UTF-8 encoding
            output_lines = []
            for key, value in scorecard_statistics.items():
                # Format the value without quotes for strings
                if isinstance(value, str):
                    formatted_value = value
                elif isinstance(value, (int, np.integer)):
                    formatted_value = f"{value:,}"
                elif isinstance(value, (float)):
                    formatted_value = f"{value:.2f}".rstrip('0')
                else:
                    formatted_value = str(value)
                output_lines.append(f"{key}: {formatted_value}")

            output = '\n'.join(output_lines)

            with open(scorecard_statistics_path, 'w', encoding='utf-8') as f:
                f.write(output)

            if os.path.exists(scorecard_statistics_path):
                print(
                    f"\nScorecard statistics:\n  {os.path.basename(scorecard_statistics_path)}",
                )
            return scorecard_statistics_path
        else:
            return scorecard_statistics

    def plot(self, plot=None, **kwargs):
        """
        Plot a specified plot type and save it as a file, returning the path.

        Example usage:
        ----------------
        import ghsci
        r = ghsci.example()
        r.plot('choropleth')
        """
        if plot is None:
            plot_types = "', '".join(
                [
                    x
                    for x in region_functions['plot']['functions']
                    if x != 'plot'
                ],
            )
            print(
                f"Please specify one of the following plot types: '{plot_types}'.",
            )
            return None
        if plot == 'choropleth':
            path = self.choropleth(**kwargs)
        elif plot == 'access_profile':
            path = self.access_profile(**kwargs)
        return path

    ## access profile radar chart
    def access_profile(
        self,
        city_stats: dict = None,
        title: str = None,
        phrases: dict = None,
        cmap=None,
        width: int = 80,
        height: int = 100,
        dpi: int = 300,
        legend_xy: tuple = (0.5, -0.15),
        legend_anchor: str = 'upper center',
        legend_width: int = 80,
        path: str = None,
        locale_profile=None,
    ):
        """
        Generates a radar chart for city liveability profiles.

        Expands on https://www.python-graph-gallery.com/web-circular-barplot-with-matplotlib
        -- A python code blog post by Yan Holtz, in turn expanding on work of Tomás Capretto and Tobias Stadler.
        Height and width are given in milimeters.

        Labels, legend and title are assembled in logical order and only
        shaped/reordered for right-to-left display immediately before
        rendering (see _report_locales.mpl_text).
        """
        import matplotlib.colors as mpl_colors
        import matplotlib.pyplot as plt
        from _utils import fpdf2_mm_scale, mpl_text

        if phrases is None:
            phrases = self.get_phrases()
        if city_stats is None:
            city_stats = self.get_city_stats(phrases=phrases)
        if title is None:
            title = phrases['Population % with access within 500m to...']
        if cmap is None:
            from subprocesses.batlow import batlow_map as cmap
        if path is None:
            figure_path = f'{self.config["region_dir"]}/figures'
            if not os.path.exists(figure_path):
                os.mkdir(figure_path)
            path = f"{figure_path}/access_profile_{phrases['language']}.jpg"
        width = fpdf2_mm_scale(width)
        height = fpdf2_mm_scale(height)
        figsize = (width, height)
        # Values for the x axis
        ANGLES = np.linspace(
            0.15,
            2 * np.pi - 0.05,
            len(city_stats['access']),
            endpoint=False,
        )
        VALUES = city_stats['access'].values
        COMPARISON = city_stats['percentiles']['p50']
        INDICATORS = city_stats['access'].index
        # Colours
        GREY12 = '#1f1f1f'
        norm = mpl_colors.Normalize(vmin=0, vmax=100)
        COLORS = cmap(list(norm(VALUES)))
        # Initialize layout in polar coordinates
        textsize = 10
        fig, ax = plt.subplots(
            figsize=figsize,
            subplot_kw={'projection': 'polar'},
        )
        # Set background color to white, both axis and figure.
        # fig.patch.set_facecolor('white')
        # ax.set_facecolor('white')
        ax.set_theta_offset(1.2 * np.pi / 2)
        ax.set_ylim(-50, 125)
        # Add geometries to the plot -------------------------------------
        # Add bars to represent the cumulative track lengths
        ax.bar(ANGLES, VALUES, color=COLORS, alpha=0.9, width=0.52, zorder=10)
        # Add dots to represent the mean gain
        comparison_text = mpl_text(
            phrases['25 city comparison'],
            locale_profile,
            wrap_width=legend_width,
            rewrap=True,
        )
        dots = ax.scatter(ANGLES, COMPARISON, s=60, color=GREY12, zorder=11)
        # Add interquartile comparison reference lines
        lines = ax.vlines(
            ANGLES,
            city_stats['percentiles']['p25'],
            city_stats['percentiles']['p75'],
            color=GREY12,
            zorder=11,
        )
        # Add labels for the indicators, percentage rings and centre title
        LABELS = access_profile_labels(
            INDICATORS,
            VALUES,
            phrases,
            locale_profile,
        )
        style_access_profile_axes(
            ax,
            ANGLES,
            LABELS,
            title,
            phrases,
            locale_profile,
            textsize=textsize,
        )
        # locate position of legend
        ax.legend(
            [(dots, lines)],
            [comparison_text],
            scatteryoffsets=[0.5],
            loc=legend_anchor,
            bbox_to_anchor=(legend_xy[0], legend_xy[1]),
        )
        fig.savefig(path, dpi=dpi, transparent=True)
        plt.close(fig)
        return path


def get_citations(config, language, reporting_template):
    citations = {
        'study_citations': 'https://www.healthysustainablecities.org',
        'series_citation': 'Higgs, C., Resendiz, E., Lowe, M., Salvo, D., Hinckson, E., Adlakha, D., Liu, S., Boeing, G., Cerin, E., Schipperijn, J., Schifanella, R., Sallis, J., Heikinheimo, V., Arundel, J., Vernez Moudon, A., Giles-Corti, B. (Eds.) (2023-). 1000 Cities Challenge report series. Global Observatory of Healthy and Sustainable Cities.',
        'series_citation_doi': 'https://doi.org/10.6084/m9.figshare.c.8339173',
        'software_citation': 'Higgs C, Lowe M, Giles-Corti B, Boeing G, Delclòs-Alió X, Puig-Ribera A, et al. Global Healthy and Sustainable City Indicators: Collaborative development of an open science toolkit for calculating and reporting on urban indicators internationally. Environment and Planning B: Urban Analytics and City Science. 2024;52(5):23998083241292102. https://doi.org/10.1177/23998083241292102.',
        'policy_citation': 'Lowe M, Adlakha D, Sallis JF, Salvo D, Cerin E, Moudon AV, et al. City planning policies to support health and sustainability: an international comparison of policy indicators for 25 cities. The Lancet Global Health. 2022;10(6):e882-e94. https://doi.org/10.1016/S2214-109X(22)00069-9.',
        'spatial_citation': 'Boeing G, Higgs C, Liu S, Giles-Corti B, Sallis JF, Cerin E, et al. Using open data and open-source software to develop spatial indicators of urban design and transport features for achieving healthy and sustainable cities. The Lancet Global Health. 2022;10(6):e907-e18. https://doi.org/10.1016/S2214-109X(22)00072-9.',
        'thresholds_citation': 'Cerin E, Sallis JF, Salvo D, Hinckson E, Conway TL, Owen N, et al. Determining thresholds for spatial urban design and transport features that support walking to create healthy and sustainable cities: findings from the IPEN Adult study. The Lancet Global Health. 2022;10(6):e895-e906. https://doi.org/10.1016/S2214-109X(22)00068-7 ',
        'guhvi_citation': 'Turner R, Higgs C, Sun C, Resendiz E, Peng K, Cheng X, et al. Development and validation of the Global Urban Heat Vulnerability Index (GUHVI). Urban Climate. 2025;64:102716. https://doi.org/10.1016/j.uclim.2025.102716.',
        'lpugs_citation': 'Turner R, Higgs C, Heikinheimo V, Hunter R, Vargas JCB, Liu S, et al. Internationally Validated Open Access Indicators of Large Public Urban Green Space for Healthy and Sustainable Cities. Geographical Analysis. 2025;57(4):793-808. https://doi.org/10.1111/gean.70023.',
        'colour_citation': 'Crameri, F. (2018). Scientific colour-maps (3.0.4). Zenodo. https://doi.org/10.5281/zenodo.1287763',
        'citations': '{citation_series}: {study_citations}\n\n{citation_population}: {region_population_citation}\n\n{citation_boundaries}: {region_urban_region_citation}\n\n{citation_features}: {region_OpenStreetMap_citation}\n\n{citation_colour}: {colour_citation}',
    }
    if 'policy' in reporting_template:
        citations['study_citations'] = (
            citations['study_citations']
            + '\n\n'
            + citations['policy_citation']
        )
    if 'spatial' in reporting_template:
        citations['study_citations'] = (
            citations['study_citations']
            + '\n\n'
            + citations['spatial_citation']
            + '\n\n'
            + citations['thresholds_citation']
        )
        if 'gee' in config and config['gee'] is True:
            citations['study_citations'] = (
                citations['study_citations']
                + '\n\n'
                + citations['guhvi_citation']
                + '\n\n'
                + citations['lpugs_citation']
            )
    citations['study_citations'] = (
        citations['study_citations'] + '\n\n' + citations['software_citation']
    )
    if language == 'English':
        citations['citation_doi'] = (
            '{author_names}. {year}. {title_series_line1}: {title_city}—{title_series_line2} ({vernacular}). In '
            + citations['series_citation']
            + ' {city_doi}'
        )
    else:
        citations['citation_doi'] = (
            '{author_names}. {year}. {title_series_line1}: {title_city}—{title_series_line2} ({vernacular}). {translation}. In '
            + citations['series_citation']
            + ' {city_doi}'
        )
    return citations


def help(help='brief'):
    import inspect

    help_text = (
        '\nCalculate and report on indicators for healthy, sustainable cities worldwide in four steps: configure, analysis, generate and compare.\n'
        f'A study region is configured using a .yml file that is kept with the data it describes, under process/data: either in a "configuration" folder within the region\'s own data folder (recommended, and what "configure <codename>" creates), or directly in the data folder.  A worked example has been provided in process/data/examples/{example_codename}, along with the data required to run it, and may be loaded by running ghsci.example().  This can be used to understand the process of analysis, generating resources, validation and comparison using the guiding resources at https://github.com/healthysustainablecities/global-indicators/wiki\n',
        'The following Python code loads the example region and performs a basic analysis:\n',
        'from subprocesses import ghsci',
        'r = ghsci.example()',
        'r.analysis()',
        'r.generate()\n',
        'The example configuration file provides a template that can be edited using a text editor to specify data sources for a new study region and saved using a codename for that city.  Analysis may then proceed similarly using the name of the configuration file you saved\n',
        'r = ghsci.Region("new_study_region_codename")',
        'r.analysis()',
        'r.generate()',
        'r.compare("ES_Las_Palmas_2025")\n',
        'The compare method will display a comparison of the analysis outputs for the new study region with those of another region, in this case the provided example.  There are multiple uses for this as demonstrated in the website instructions linked above.\n',
        'There are more utility functions available in the ghsci.Region class, including methods to create and drop databases, generate reports, and to access and manipulate data in the database.  These are documented in the example materials online and in the example Jupyter notebook.  Optional functions for advanced usage are summarised using the help function on a region object once loaded in the manner described above: \nr.help().\n',
        'The ghsci module contains additional functions, in particular for generating policy reports on demand without a study region configuration file. To find out more about the broader functionality of the module, run\nghsci.help("more").\n',
        'Sometimes things can go wrong; for guidance on how to ask for help and resolve issues please visit:\nhttps://github.com/healthysustainablecities/global-indicators/wiki/9.-Frequently-Asked-Questions-(FAQ)',
    )
    if help == 'brief':
        [print(x) for x in help_text]
    else:
        for function_name, description in ghsci_functions.items():
            try:
                function = getattr(sys.modules[__name__], function_name)
                if callable(function):
                    args = inspect.signature(function)
                    doc = inspect.getdoc(function)
                    print(f"\n{function_name}{args}")
                    print(f"    {description}")
                    print(f"    Documentation:\n{doc}")
                    print('--------------------')
            except AttributeError:
                print(f"Function {function_name} not found.\n")


def example(region: str = 'default'):
    """Load the example study region.

    'default' loads the bundled example, and 'ee' its Earth Engine
    variant.  Any other value is passed through to Region(), so that a
    co-located configuration may also be loaded by path, for example:
    ghsci.example('data/examples/ES_Las_Palmas_2025')
    """
    if region == 'default':
        codename = example_codename
    elif region == 'ee':
        codename = f'{example_codename}-ee'
    else:
        return Region(region)
    print(
        f"\nExample study region loaded.  Loading the configured example region as a variable 'r' by running 'r = ghsci.example()' is equivalent to running 'r = ghsci.Region('{codename}')' in the Python console.  To proceed with analysis using the 'r' region variable, one can enter 'r.analysis()'.  Once analysis has completed, once can then enter 'r.generate()' to generate resources.  For more information, run 'ghsci.help()'.\n",
    )
    return Region(codename)


def describe(variable: str) -> str:
    """Describe an output variable name in plain language.

    Resolution is rule-based, so regionally customised variants (custom
    destinations, distances, or thresholds) are described without
    requiring a curated entry, and an unrecognised name resolves to a
    humanised form of itself.  For example:
    ghsci.describe('pop_pct_access_500m_fresh_food_market_score')
    """
    import data_dictionary

    return data_dictionary.describe(variable)


# Allow for project setup to run from different directories; potentially outside docker
# This means project configuration and set up can be verified in externally launched tests
if os.path.exists(f'{os.getcwd()}/../global-indicators.sh'):
    folder_path = os.path.abspath(f'{os.getcwd()}/../')
    sys.path.append(os.path.abspath('./subprocesses'))
elif os.path.exists(f'{os.getcwd()}/../../global-indicators.sh'):
    folder_path = os.path.abspath(f'{os.getcwd()}/../../')
    sys.path.append(os.path.abspath('.'))
else:
    folder_path = os.getcwd()

# the software release, and the Docker image providing the environment it
# is run in; these are versioned independently, as a release may not
# require a new image
__version__ = get_env_var('GHSCI_RELEASE')
__environment__ = get_env_var('GHSCI_VERSION')

config_path = f'{folder_path}/process/configuration'
data_path = f'{folder_path}/process/data'

# Load project configuration files
required_config_files = [
    'config.yml',
    'osm_open_space.yml',
    'indicators.yml',
    'indicators-ee.yml',
    '_report_configuration.xlsx',
    'policies.yml',
    '_report_configuration.xlsx',
]
missing_files = [
    f
    for f in required_config_files
    if not os.path.exists(f'{config_path}/{f}')
]
if missing_files:
    initialise_configuration()

region_names = get_region_names()
settings = load_yaml(f'{config_path}/config.yml')
# datasets.yml is an optional, user-created file (no longer shipped as a
# template).  Where present it may define shared dataset definitions
# referenced by a study region configuration by name, and/or a legacy
# 'gtfs' block; where absent, region configurations define their datasets
# inline (the recommended approach) and GTFS defaults are resolved from
# config.yml / GTFS_DEFAULTS via resolve_gtfs_setting().
_datasets_path = f'{config_path}/datasets.yml'
datasets = load_yaml(_datasets_path) if os.path.isfile(_datasets_path) else {}
osm_open_space = load_yaml_with_template_defaults('osm_open_space.yml')
_indicators_file = (
    'indicators-ee.yml' if os.environ.get('GHSCI_EE') else 'indicators.yml'
)
indicators = load_yaml(f'{config_path}/{_indicators_file}')
policies = load_yaml(f'{config_path}/policies.yml')
# The reference catalogue of potential indicators.  Permutable elements of
# variable names (destinations, distances, network measures) are represented
# by placeholders here, so this is not a lookup for concrete variable names:
# describe() resolves those.
dictionary = (
    pd.read_csv(f'{config_path}/assets/output_data_dictionary.csv')
    .rename(columns={'Indicator': 'Description'})
    .set_index('Variable')
)

# Load OpenStreetMap destination and open space parameters
df_osm_dest = pd.read_csv(
    f'{config_path}/osm_destination_definitions.csv',
).replace(np.nan, 'NULL', regex=True)


# Set up date and time
os.environ['TZ'] = settings['project']['analysis_timezone']
time.tzset()
date = time.strftime('%Y-%m-%d')
date_hhmm = time.strftime('%Y-%m-%d_%H%M')


# Database setup
os.environ['PGHOST'] = settings['sql']['db_host']
os.environ['PGPORT'] = str(settings['sql']['db_port'])
os.environ['PGUSER'] = settings['sql']['db_user']
os.environ['PGPASSWORD'] = settings['sql']['db_pwd']

grant_query = f"""GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {settings['sql']['db_user']};
                 GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO {settings['sql']['db_user']};"""


# SQL alchemy >= 1.4 warns about planned deprecations in version 2
# however, Pandas / Geopandas doesn't yet support the new syntax
# and migration of syntax is not straightforward
# (warnings are obscure); hence ignoring warnings
# and pinning sqlalchemy < 2.0
os.environ['SQLALCHEMY_SILENCE_UBER_WARNING'] = '1'

example_codename = 'ES_Las_Palmas_2025'

region_functions = {
    'core': {
        'description': 'The basic workflow for calculating and reporting on indicators for healthy and sustainable cities, to be run in the following order:',
        'functions': ['analysis', 'generate', 'compare'],
    },
    'analysis workflow': {
        'description': 'The individual steps in the analysis workflow, to be run in the following order',
        'functions': [
            '_create_database',
            '_create_study_region',
            '_create_osm_resources',
            '_create_network_resources',
            '_create_population_grid',
            '_create_destinations',
            '_create_open_space_areas',
            '_create_neighbourhoods',
            '_create_destination_summary_tables',
            '_link_urban_covariates',
            '_gtfs_analysis',
            '_neighbourhood_analysis',
            '_area_analysis',
        ],
    },
    'generating resources': {
        'description': 'Additional functions for generating specific resources following analysis:',
        'functions': [
            'generate_report',
            'choropleth',
            'to_csv',
            'export_dashboard',
            'composite_index',
        ],
    },
    'retrieving data': {
        'description': 'Additional functions for retrieving specific data following analysis:',
        'functions': [
            'indicator_summary',
            'get_tables',
            'get_df',
            'get_gdf',
            'get_geojson',
            'get_bbox',
            'get_bbox_string',
            'get_centroid',
            'get_phrases',
            'get_city_stats',
            'get_indicators',
            'get_metadata',
            'get_policy_setting',
            'get_policy_checklist',
            'get_scorecard_statistics',
        ],
    },
    'importing data': {
        'description': 'Additional functions for importing external data to the study region database once created:',
        'functions': ['ogr_to_db', 'raster_to_db'],
    },
    'plotting': {
        'description': 'Additional functions for plotting specific data following analysis:',
        'functions': ['plot', 'choropleth', 'access_profile'],
    },
    'other functions': {
        'description': 'Additional functions that can help if you get stuck:',
        'functions': ['dump', 'drop', 'help'],
    },
}

ghsci_functions = {
    'Region': 'Load a study region for analysis and reporting.  Supply the codename of a configured study region, or a path to a configuration file relative to the process folder.  For example:\n r = ghsci.Region("ES_Las_Palmas_2025")\n r = ghsci.Region("data/MX/MX_Mexicali_2025.yml")',
    'example': 'Load the example study region.  For example:\n r = ghsci.example()',
    'generate_policy_report': "Generate a policy report for the study region.  For example:\n xlsx = './data/policy_review/Urban policy checklist_1000 Cities Challenge_version 1.0.1 - YOUR CITY.xlsx'\nr.generate_policy_report(xlsx)",
    'describe': 'Describe an output variable name in plain language.  For example:\n ghsci.describe("pop_walkability")',
    'Series': "Load a longitudinal series of study region timepoints for comparison over time, using a series configuration file (e.g. located with its data, like data/AU/AU_Melbourne_series.yml) or a list of codenames.  For example:\n s = ghsci.Series('AU_Melbourne_series')\n s = ghsci.Series(['AU_Melbourne_2016', 'AU_Melbourne_2021', 'AU_Melbourne_2026'])\n s.validate_alignment()\n s.equity_summary()\n s.generate_report()",
    'compare_longitudinal': "Compare a list of study region timepoints as a longitudinal series, printing the city summary panel.  For example:\n s = ghsci.compare_longitudinal(['AU_Melbourne_2016', 'AU_Melbourne_2021'])",
    'describe_series': "Describe the timepoint variants defined by a study region configuration's 'series' block (or a series configuration file) without loading their regions, flagging configured data not yet in place.  For example:\n ghsci.describe_series('AU_Melbourne_1000m')",
    'series_analysis': "Run analysis (and optionally generate outputs) for each timepoint of a series, skipping any not yet ready.  For example:\n ghsci.series_analysis('AU_Melbourne_1000m', generate=True)",
    'dump': 'Back up a study region database to a portable dump file, to keep or restore on another computer.  For example:\n ghsci.dump("ES_Las_Palmas_2025")',
    'restore': 'Restore a study region database from a dump file made by ghsci.dump.  For example:\n ghsci.restore("data/_database_backups/es_las_palmas_2025_20260926.dump")',
    'help': 'Provide help on the use of the ghsci class.  For example:\n ghsci.help("more")',
}

reports = {
    'policy': 'policy indicators',
    'policy_spatial': 'policy and spatial indicators',
    'policy_spatial_ee': 'policy and spatial indicators',
    'spatial': 'spatial indicators',
    'spatial_ee': 'spatial indicators',
    'policy_longitudinal': 'policy indicators over time',
    'spatial_longitudinal': 'spatial indicators over time',
    'policy_spatial_longitudinal': 'policy and spatial indicators over time',
}


def Series(series, labels: list = None, reference=None):
    """Load a longitudinal series of study region timepoints.

    Supply the name or path of a series configuration file (preferably
    located with its data, e.g. data/AU/AU_Melbourne_series.yml), or a list
    of study region codenames, configuration paths or Region objects for a
    runtime series with default settings.  For example:
     s = ghsci.Series('AU_Melbourne_series')
     s = ghsci.Series(['AU_Melbourne_2016', 'AU_Melbourne_2021'])
    """
    try:
        from subprocesses.longitudinal import Series as _Series
    except ImportError:
        from longitudinal import Series as _Series

    return _Series(series, labels=labels, reference=reference)


def compare_longitudinal(regions: list, labels: list = None, reference=None):
    """Compare a list of study region timepoints as a longitudinal series.

    Returns the Series (ordered by year) after printing its city summary
    panel.  For example:
     s = ghsci.compare_longitudinal(['AU_Melbourne_2016', 'AU_Melbourne_2021'])
    """
    try:
        from subprocesses.longitudinal import (
            compare_longitudinal as _compare_longitudinal,
        )
    except ImportError:
        from longitudinal import compare_longitudinal as _compare_longitudinal

    return _compare_longitudinal(regions, labels=labels, reference=reference)


def describe_series(series):
    """Describe the timepoints of a series without loading its regions.

    For a study region configuration defining a 'series' of variants (or a
    series configuration file), lists each timepoint's codename, label,
    year, overridden parameters and configured input data, flagging data
    that cannot yet be located.  No database is accessed, so this may be
    used to check a series configuration before its data are in place.
    For example:
     ghsci.describe_series('AU_Melbourne_1000m')
    """
    try:
        from subprocesses.longitudinal import (
            describe_series as _describe_series,
        )
    except ImportError:
        from longitudinal import describe_series as _describe_series

    return _describe_series(series)


def series_analysis(series, generate: bool = False):
    """Run analysis (and optionally generate outputs) for each series timepoint.

    Timepoints whose configuration or data checks fail are reported and
    skipped, so the remaining timepoints are still processed.  For example:
     ghsci.series_analysis('AU_Melbourne_1000m')
    """
    try:
        from subprocesses.longitudinal import (
            series_analysis as _series_analysis,
        )
    except ImportError:
        from longitudinal import series_analysis as _series_analysis

    return _series_analysis(series, generate=generate)


def dump(region=None, path=None, database: str = None):
    """Back up a study region's database to a portable dump file.

    region is a Region, codename or configuration path; alternatively give
    a bare database name as database.  path is a folder or .dump file, by
    default process/data/_database_backups.  For example:
     ghsci.dump('ES_Las_Palmas_2025')
     ghsci.dump(database='mx_mexicali_2025_uli_net0815')
    """
    try:
        from subprocesses._database_backup import dump_database
    except ImportError:
        from _database_backup import dump_database

    if region is not None and not isinstance(region, Region):
        region = Region(region)
    if region is None and database is None:
        print('Give a region (codename or configuration path) or database.')
        return None
    return dump_database(region, path=path, database=database)


def restore(path: str, overwrite: bool = False):
    """Restore a study region database from a dump made by ghsci.dump.

    The database is re-created under its original name.  An existing
    database is only replaced with overwrite=True, after confirmation.
    For example:
     ghsci.restore('data/_database_backups/es_las_palmas_2025_20260926.dump')
    """
    try:
        from subprocesses._database_backup import restore_database
    except ImportError:
        from _database_backup import restore_database

    return restore_database(path, overwrite=overwrite)


def main():
    print(
        f'\nGlobal Healthy Liveable City Indicators, version {__version__}\n\nRegion code names for running scripts:\n\n{" ".join(region_names)}\n',
    )
    return region_names


if __name__ == '__main__':
    main()
# else:
# print(f'\nGlobal Healthy Liveable City Indicators, version {__version__}')
