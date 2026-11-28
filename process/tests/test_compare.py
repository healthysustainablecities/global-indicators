"""Regression tests for plain-language comparison labels (issue #664)."""

import ast
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import pandas as pd

_PROCESS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROCESS_DIR not in sys.path:
    sys.path.insert(0, _PROCESS_DIR)

_ORIGINAL_GHSCI = sys.modules.get('subprocesses.ghsci')
_STUBBED_GHSCI = False

try:
    import compare
except ModuleNotFoundError:

    class _RegionStub:
        """Minimal Region stand-in when database drivers are absent."""

        def compare(self, reference, save=False, descriptions=False):
            """Delegate comparison to compare.compare as ghsci.Region does."""
            return compare.compare(
                a=reference,
                b=self,
                save=save,
                descriptions=descriptions,
            )

    stub = types.ModuleType('subprocesses.ghsci')
    stub.Region = _RegionStub
    stub.date_hhmm = '2026-01-01_0000'
    stub.get_region_names = lambda: []
    sys.modules['subprocesses.ghsci'] = stub
    _STUBBED_GHSCI = True
    import compare


def tearDownModule():
    """Restore sys.modules if a lightweight stub was installed."""
    if _STUBBED_GHSCI:
        if _ORIGINAL_GHSCI is None:
            sys.modules.pop('subprocesses.ghsci', None)
        else:
            sys.modules['subprocesses.ghsci'] = _ORIGINAL_GHSCI
        sys.modules.pop('compare', None)


class _StubRegion(compare.Region):
    """In-memory Region subclass that satisfies isinstance(..., Region)."""

    def __init__(self, codename, df, region_dir='.'):
        self.codename = codename
        self.yaml = f'{codename}.yml'
        self.header = f'Header for {codename}'
        self.config = {
            'region_dir': region_dir,
            'city_summary': 'indicators_region',
        }
        self._df = df

    def get_df(self, table):
        """Return the stubbed region summary table."""
        return self._df if table == 'indicators_region' else None


def _make_region(codename, df, region_dir=None):
    """Build a minimal Region instance for comparison tests."""
    return _StubRegion(codename, df, region_dir=region_dir or '.')


class TestCompareDescriptions(unittest.TestCase):
    """Comparison tables optionally show plain-language descriptions."""

    def setUp(self):
        """Initialise two synthetic region summary frames for comparison."""
        self.a_df = pd.DataFrame(
            [
                {
                    'Continent': 'North America',
                    'study_region': 'Mexicali',
                    'pop_pct_access_500m_fresh_food_market_score': 16.0,
                    'pop_walkability': 0.6,
                },
            ],
        )
        self.b_df = pd.DataFrame(
            [
                {
                    'Continent': 'North America',
                    'study_region': 'Mexicali',
                    'pop_pct_access_500m_fresh_food_market_score': 14.2,
                    'pop_walkability': 0.7,
                },
            ],
        )
        self.a_region = _make_region('MX_Mexicali_2025-original', self.a_df)
        self.b_region = _make_region('MX_Mexicali_2025-MZA', self.b_df)

    def test_default_uses_raw_variable_names(self):
        """Default comparisons retain raw variable names on the index."""
        table = compare.build_comparison_table(
            self.a_region,
            self.a_df,
            [self.b_region],
            [self.b_df],
        )
        self.assertEqual(
            list(table.index),
            [
                'Continent',
                'study_region',
                'pop_pct_access_500m_fresh_food_market_score',
                'pop_walkability',
            ],
        )
        self.assertIsNone(table.index.name)

    def test_plain_descriptions(self):
        """Plain descriptions resolve output variables via data_dictionary."""
        for option in (True, 'plain', 'PLAIN'):
            with self.subTest(descriptions=option):
                table = compare.build_comparison_table(
                    self.a_region,
                    self.a_df,
                    [self.b_region],
                    [self.b_df],
                    descriptions=option,
                )
                self.assertEqual(table.index.name, 'Indicator')
                self.assertEqual(
                    list(table.index),
                    [
                        'Continent',
                        'Study region',
                        'Percentage of population with access within 500 m '
                        'of a fresh food market / supermarket (source: '
                        'OpenStreetMap or custom data) (population weighted)',
                        'Average walkability index (population weighted)',
                    ],
                )
                self.assertAlmostEqual(
                    table.loc[
                        'Average walkability index (population weighted)',
                        'difference',
                    ],
                    0.1,
                )

    def test_extended_descriptions_include_variable_names(self):
        """Extended descriptions append bracketed variable names."""
        table = compare.build_comparison_table(
            self.a_region,
            self.a_df,
            [self.b_region],
            [self.b_df],
            descriptions='extended',
        )
        self.assertEqual(table.index.name, 'Indicator')
        self.assertEqual(
            list(table.index),
            [
                'Continent',
                'Study region (study_region)',
                'Percentage of population with access within 500 m of a fresh '
                'food market / supermarket (source: OpenStreetMap or custom '
                'data) (population weighted) '
                '(pop_pct_access_500m_fresh_food_market_score)',
                'Average walkability index (population weighted) '
                '(pop_walkability)',
            ],
        )

    def test_duplicate_plain_descriptions_are_disambiguated(self):
        """Variables sharing a plain-language label retain variable names."""
        a_df = pd.DataFrame([{'study_region': 'Mexicali', 'City': 'Mexicali'}])
        b_df = pd.DataFrame([{'study_region': 'Mexicali', 'City': 'Mexicali'}])
        table = compare.build_comparison_table(
            self.a_region,
            a_df,
            [self.b_region],
            [b_df],
            descriptions=True,
        )
        self.assertEqual(
            list(table.index),
            ['Study region (study_region)', 'Study region (City)'],
        )

    def test_invalid_descriptions_option_raises(self):
        """Invalid description modes raise ValueError."""
        for invalid in ('unknown', '', 2):
            with self.subTest(descriptions=invalid):
                with self.assertRaises(ValueError):
                    compare.build_comparison_table(
                        self.a_region,
                        self.a_df,
                        [self.b_region],
                        [self.b_df],
                        descriptions=invalid,
                    )

    def test_compare_and_save_csv_with_descriptions(self):
        """Region and module compare() export labelled CSV comparisons."""
        with self.assertRaises(ValueError):
            compare.load_comparison_region(types.SimpleNamespace())
        with tempfile.TemporaryDirectory() as tmpdir:
            a_reg = _make_region('ref_city', self.a_df, tmpdir)
            b_reg = _make_region('comp_city', self.b_df, tmpdir)
            c_reg = _make_region('comp_city_2', self.b_df, tmpdir)
            result = compare.compare(
                a_reg,
                [b_reg, c_reg],
                save=True,
                descriptions='extended',
            )
            self.assertEqual(result.index.name, 'Indicator')
            self.assertIn('Study region (study_region)', result.index)
            files = [f for f in os.listdir(tmpdir) if f.endswith('.csv')]
            self.assertEqual(len(files), 1)
            saved = pd.read_csv(os.path.join(tmpdir, files[0]))
            self.assertEqual(saved.columns[0], 'Indicator')
            self.assertIn(
                'Study region (study_region)',
                saved['Indicator'].tolist(),
            )
            method_result = b_reg.compare(a_reg, descriptions='plain')
            self.assertEqual(method_result.index.name, 'Indicator')
            self.assertIn('Study region', method_result.index)

    def test_region_compare_forwards_descriptions(self):
        """ghsci.Region.compare exposes and forwards descriptions=False."""
        ghsci_path = os.path.join(_PROCESS_DIR, 'subprocesses', 'ghsci.py')
        with open(ghsci_path, encoding='utf-8') as handle:
            tree = ast.parse(handle.read(), filename=ghsci_path)
        region_cls = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'Region'
        )
        compare_fn = next(
            node
            for node in region_cls.body
            if isinstance(node, ast.FunctionDef) and node.name == 'compare'
        )
        arg_names = [arg.arg for arg in compare_fn.args.args]
        self.assertEqual(
            arg_names,
            ['self', 'reference', 'save', 'descriptions'],
        )
        defaults = [
            ast.literal_eval(d) for d in compare_fn.args.defaults
        ]
        self.assertEqual(defaults, [False, False])

    def test_cli_main_flags(self):
        """CLI main() forwards --descriptions, --extended, and --save."""
        cases = [
            (['compare.py', 'ref', 'comp'], False, False),
            (['compare.py', 'ref', 'comp', '--descriptions'], False, True),
            (['compare.py', 'ref', 'comp', '--extended'], False, 'extended'),
            (
                ['compare.py', 'ref', 'comp1', 'comp2', '--save', '--extended'],
                True,
                'extended',
            ),
        ]
        for argv, expected_save, expected_desc in cases:
            with self.subTest(argv=argv):
                with (
                    mock.patch.object(sys, 'argv', argv),
                    mock.patch.object(compare, 'compare') as mock_compare,
                ):
                    compare.main()
                positional = [a for a in argv[1:] if not a.startswith('--')]
                expected_b = (
                    positional[1]
                    if len(positional) == 2
                    else positional[1:]
                )
                mock_compare.assert_called_once_with(
                    argv[1],
                    expected_b,
                    save=expected_save,
                    descriptions=expected_desc,
                )
        with (
            mock.patch.object(
                sys,
                'argv',
                ['compare.py', 'ref', 'comp', '--bogus'],
            ),
            self.assertRaises(SystemExit),
        ):
            compare.main()
