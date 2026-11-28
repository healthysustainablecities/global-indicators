"""Compare a reference city to one or more comparison cities, and save the comparison as a CSV file."""

import os
import sys

import pandas as pd
from subprocesses.data_dictionary import describe
from subprocesses.ghsci import Region, date_hhmm, get_region_names


def check_arguments(positional=None):
    args = sys.argv[1:] if positional is None else positional
    if len(args) < 2:
        sys.exit(
            f"""Compare a reference city to one or more comparison cities, and save the comparison as a CSV file.\n\nThis process is run by entering codenames from the list of configured cities {get_region_names()} that have been fully analysed with resources generated:\npython compare.py <reference> <comparison> [comparison2 ...] [--descriptions] [--extended] [--save]\n\nAlternatively, the process can be run by entering the shortcut command:\ncompare <reference> <comparison> [comparison2 ...] [--descriptions] [--extended] [--save]
            """,
        )


def check_codenames(codename, comparison_codename):
    if str(comparison_codename) == str(codename):
        raise ValueError(
            """Compare a reference city to a comparison city, and save the comparison as a CSV file.\n\nThe same codename was provided as reference and comparison.  This process is designed to summarise differences, and there would be none in this case.\n\nPlease try again by entering the codename of a configured city, or a path to a configuration file relative to the process folder. Configured cities that have been fully analysed with resources generated may be compared:\npython 4_compare.py <reference> <comparison>\n\nAlternatively, enter the shortcut command:\ncompare <reference> <comparison>""",
        )


def load_comparison_region(comparison):
    if isinstance(comparison, str):
        return Region(comparison)
    elif isinstance(comparison, Region):
        return comparison
    else:
        raise ValueError(
            f"Invalid type for comparison region: {type(comparison)}. Expected str or Region.",
        )


def check_region_loaded(region: Region):
    """Raise a clear error where a region's configuration did not load."""
    if region.config is None:
        raise ValueError(
            'Could not successfully retrieve configuration for '
            f'{getattr(region, "yaml", region.codename)}.  Please ensure the '
            'codename and file path provided is correct.',
        )


def resolve_regions(a, b):
    """Normalise inputs to (reference Region, [comparison Regions]).

    When 'a' is a list, a[0] is the reference and a[1:] are prepended to b
    so that b (the calling region) is always displayed last.
    """
    if isinstance(a, list):
        if not a:
            raise ValueError('List must contain at least one region.')
        b = a[1:] + (b if isinstance(b, list) else [b])
        a = a[0]
    a_region = load_comparison_region(a)
    b_list = b if isinstance(b, list) else [b]
    b_regions = [load_comparison_region(item) for item in b_list]
    for region in [a_region] + b_regions:
        check_region_loaded(region)
    for b_region in b_regions:
        check_codenames(a_region.yaml, b_region.yaml)
    return a_region, b_regions


def get_indicator_df(region: Region):
    """Return the indicators_region DataFrame for a region, raising on failure."""
    check_region_loaded(region)
    df = region.get_df('indicators_region')
    if df is None:
        indicator_file = f"{region.config['region_dir']}/{region.codename}_{region.config['city_summary']}.csv"
        if os.path.isfile(indicator_file):
            df = pd.read_csv(indicator_file)
        else:
            raise ValueError(
                f"Could not retrieve 'indicators_region' for {region.codename} or {indicator_file}. "
                'Please ensure analysis has been fully run for this region.',
            )
    return df


def format_comparison_index(columns, descriptions=False):
    """Build an optional plain-language index for comparison columns.

    When descriptions is False (or None), returns None so the caller retains
    raw variable names.  When True or 'plain', resolves each variable name via
    the data dictionary and disambiguates any duplicate descriptions with the
    variable name in brackets.  When 'extended', appends the variable name in
    brackets whenever it differs from the plain-language description.
    """
    if descriptions is False or descriptions is None:
        return None
    if descriptions is True:
        mode = 'plain'
    elif isinstance(descriptions, str) and descriptions.lower() in (
        'plain',
        'extended',
    ):
        mode = descriptions.lower()
    else:
        raise ValueError(
            f'Invalid descriptions option: {descriptions!r}. '
            "Expected False, True, 'plain', or 'extended'.",
        )

    labels = [describe(col) for col in columns]
    if mode == 'extended':
        labels = [
            f'{label} ({col})' if label != col else label
            for label, col in zip(labels, columns, strict=True)
        ]
    else:
        counts = {}
        for label in labels:
            counts[label] = counts.get(label, 0) + 1
        labels = [
            f'{label} ({col})' if counts[label] > 1 else label
            for label, col in zip(labels, columns, strict=True)
        ]
    return pd.Index(labels, name='Indicator')


def build_comparison_table(
    a_region,
    a_df,
    b_regions,
    b_dfs,
    descriptions=False,
):
    """Build and return a comparison DataFrame, reporting on column coverage."""
    import numpy as np

    shared_columns = [
        col for col in a_df.columns if all(col in df.columns for df in b_dfs)
    ]
    index = format_comparison_index(shared_columns, descriptions=descriptions)
    for b_region, b_df in zip(b_regions, b_dfs):
        unshared = [col for col in b_df.columns if col not in shared_columns]
        if unshared:
            print(f'\nColumns unique to {b_region.codename}: {unshared}')
    unshared_a = [col for col in a_df.columns if col not in shared_columns]
    if unshared_a:
        print(
            f'\nColumns unique to {a_region.codename} (reference): {unshared_a}',
        )
    print(f'\nColumns shared across all datasets: {shared_columns}')

    table = pd.DataFrame({a_region.codename: a_df[shared_columns].iloc[0]})
    for b_region, b_df in zip(b_regions, b_dfs):
        table[b_region.codename] = b_df[shared_columns].iloc[0].values

    if len(b_regions) == 1:
        a_vals = pd.to_numeric(table[a_region.codename], errors='coerce')
        b_vals = pd.to_numeric(table[b_regions[0].codename], errors='coerce')
        table['difference'] = b_vals - a_vals
        table.replace([np.inf, -np.inf], np.nan, inplace=True)
        table['% change'] = 100 * (b_vals - a_vals) / a_vals

    if index is not None:
        table.index = index

    return table


def compare(a, b, save=False, descriptions=False):
    """Compare reference region 'a' against one or more regions 'b'.

    'a' is the reference region (or a list where a[0] is the reference and
    a[1:] are additional comparisons); 'b' is the calling/final region.
    Results show 'a' first, followed by any middle regions, then 'b' last.
    For a single comparison region, absolute difference and relative
    percentage change 100*(b - a)/a are also shown.  Set descriptions=True
    (or 'plain') for plain-language indicator labels, or 'extended' to
    include the variable name in brackets.
    """
    a_region, b_regions = resolve_regions(a, b)
    print(b_regions[-1].header)

    a_df = get_indicator_df(a_region)
    b_dfs = [get_indicator_df(region) for region in b_regions]

    comparison = build_comparison_table(
        a_region,
        a_df,
        b_regions,
        b_dfs,
        descriptions=descriptions,
    )
    b_names = '_'.join(br.codename for br in b_regions)
    print(
        f'\nComparison of {b_names} against {a_region.codename} (reference):',
    )

    if len(comparison) == 0:
        sys.exit(
            f'The results contained in the generated summaries for {a_region.codename} and {b_names} are identical.',
        )

    if save:
        save_name = f'compare_{a_region.codename}_{b_names}_{date_hhmm}.csv'
        comparison.to_csv(f"{b_regions[-1].config['region_dir']}/{save_name}")
        print(f'\nComparison saved as {save_name}\n')

    return comparison


def main():
    """Run study region comparison from the command line."""
    arguments = sys.argv[1:]
    options = {a for a in arguments if a.startswith('--')}
    positional = [a for a in arguments if not a.startswith('--')]
    unknown = options - {'--descriptions', '--extended', '--save'}
    if unknown:
        sys.exit(f'Unrecognised option(s): {", ".join(sorted(unknown))}')
    check_arguments(positional)
    reference_codename = positional[0]
    comparison_codenames = positional[1:]
    b = (
        comparison_codenames[0]
        if len(comparison_codenames) == 1
        else list(comparison_codenames)
    )
    descriptions = (
        'extended'
        if '--extended' in options
        else ('--descriptions' in options)
    )
    return compare(
        reference_codename,
        b,
        save='--save' in options,
        descriptions=descriptions,
    )


if __name__ == '__main__':
    main()
