"""Fixtures synthetic only: no vehicle acquisition is represented by these tests."""
import csv
import io
import json
import math
import unittest
from unittest.mock import patch

from mini_diag import telemetry as t


class TelemetryTests(unittest.TestCase):
    def test_wide_bom_pressure_temperature_and_rpm(self):
        data = '\ufefftime,Boost [bar(a)],Temperature [°F],RPM [rpm]\n0,1.5,212,1000\n1,2.1,194,1200\n'.encode('utf-8')
        s = t.parse_csv(data)
        self.assertEqual(s['source']['encoding'], 'utf-8-sig')
        self.assertEqual(s['source']['kind'], 'imported')
        self.assertEqual(s['summary']['Boost [bar(a)]']['mean'], 180)
        self.assertEqual(s['signals'][0]['pressure_basis'], 'absolute')
        self.assertAlmostEqual(s['summary']['Temperature [°F]']['max'], 100)
        self.assertEqual(s['quality']['samples_total'], 6)
        json.dumps(s, allow_nan=False)

    def test_cp1252_semicolon_decimal_comma(self):
        text = 'Tempo;Temperatura [°C];MAP [kPa]\n0,0;20,5;101,3\n0,5;21,2;102,0\n'
        s = t.parse_csv(text.encode('cp1252'), mapping={'delimiter': ';', 'decimal': ','})
        self.assertEqual(s['source']['encoding'], 'cp1252')
        self.assertAlmostEqual(s['summary']['MAP [kPa]']['mean'], 101.65)
        self.assertEqual(s['samples'][2]['time_s'], 0.5)

    def test_explicit_long_mapping_and_unit_conversion(self):
        data = b'Timestamp;PID;Value;Units\n0;Pressione;1.0;bar\n0.1;Giri;2000;rpm\n1;Pressione;120;kPa\n'
        s = t.parse_csv(data, mapping={'signal_map': {'Pressione': {'key': 'map', 'pressure_basis': 'absolute'}}})
        self.assertEqual(s['source']['format'], 'long')
        self.assertEqual(s['summary']['map']['count'], 2)
        self.assertEqual(s['summary']['map']['mean'], 110)
        self.assertEqual(len(s['signals']), 2)

    def test_iso_timezone_offsets_refer_same_timeline(self):
        data = b'timestamp,RPM [rpm]\n2026-12-08T10:00:00+01:00,800\n2026-12-08T09:00:01Z,850\n'
        s = t.parse_csv(data)
        self.assertEqual(s['source']['time_kind'], 'iso')
        self.assertEqual(s['source']['timezone_awareness'], 'aware')
        self.assertEqual(s['samples'][1]['time_s'], 1.0)

    def test_naive_iso_not_interpreted_in_host_timezone(self):
        data = b'time,RPM [rpm]\n2026-12-08 10:00:00,800\n2026-12-08 10:00:01,900\n'
        s = t.parse_csv(data)
        self.assertEqual(s['source']['timezone_awareness'], 'naive')
        self.assertEqual(s['samples'][1]['time_s'], 1.0)

    def test_mixed_time_domains_and_ambiguous_dates_skipped(self):
        s = t.parse_csv(b'time,RPM [rpm]\n0,800\n2026-12-08T12:00:00,900\n08/12/2026,1000\n1,850\n', mapping={'delimiter': ','})
        self.assertEqual(s['quality']['rows_invalid_time'], 2)
        self.assertEqual(s['quality']['samples_total'], 2)

    def test_mixed_timezone_awareness_skipped(self):
        s = t.parse_csv(b'time,RPM [rpm]\n2026-12-08T12:00:00Z,800\n2026-12-08T12:00:01,900\n', mapping={'delimiter': ','})
        self.assertEqual(s['quality']['rows_invalid_time'], 1)

    def test_milliseconds_explicit_not_assumed_epoch(self):
        s = t.parse_csv(b'time,RPM [rpm]\n1000,800\n1500,850\n', mapping={'time_unit': 'ms'})
        self.assertEqual([x['time_s'] for x in s['samples']], [1.0, 1.5])
        self.assertEqual(s['source']['time_kind'], 'elapsed')

    def test_duplicates_missing_nonfinite_and_bad_rows(self):
        s = t.parse_csv(b'time,Value [rpm],Missing [V]\n0,800,\n0,800,\n1,NaN,\n2,1e309,\n3,900\n4,900,\n', mapping={'delimiter': ','})
        self.assertEqual(s['quality']['duplicate_samples'], 1)
        self.assertEqual(s['quality']['rows_bad_width'], 1)
        self.assertEqual(s['quality']['invalid_values'], 2)
        self.assertEqual(s['quality']['signals_missing'], 1)
        self.assertEqual(s['quality']['samples_total'], 3)
        self.assertEqual(s['summary']['Missing [V]']['status'], 'missing')

    def test_out_of_order_and_irregular_samples_preserved(self):
        s = t.parse_csv(b'time,RPM [rpm]\n0,800\n3,1200\n1,900\n')
        self.assertEqual([x['time_s'] for x in s['samples']], [0, 3, 1])
        self.assertEqual(s['quality']['out_of_order_rows'], 1)
        self.assertTrue(s['summary']['RPM [rpm]']['irregular_sampling'])

    def test_units_and_pressure_basis_are_not_guessed(self):
        s = t.parse_csv(b'time,MAP,Pedal [percent],Unknown PID [kPa]\n0,100,10,120\n')
        meta = {x['key']: x for x in s['signals']}
        self.assertEqual(meta['MAP']['unit'], '')
        self.assertEqual(meta['Unknown PID [kPa]']['pressure_basis'], 'unknown')
        self.assertEqual(meta['Pedal [percent]']['label'], 'Pedal')
        with self.assertRaises(t.TelemetryError):
            t.pair_signals(s, 'MAP', 'Unknown PID [kPa]')

    def test_same_signal_incompatible_units_split_into_separate_keys(self):
        s = t.parse_csv(b'time,pid,value,unit\n0,X,100,kPa\n1,X,1,Volt\n2,X,200,kPa\n')
        self.assertEqual(len(s['signals']), 2)
        self.assertEqual(len({x['key'] for x in s['signals']}), 2)
        self.assertEqual(s['summary']['X']['mean'], 150)
        self.assertTrue(any('separati' in x for x in s['warnings']))

    def test_pressure_basis_contradiction_rejected(self):
        with self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,P [bar(a)]\n0,1.2\n', mapping={'signals': {'P [bar(a)]': {'pressure_basis': 'relative'}}})

    def test_pairing_one_to_one_tolerance_no_forward_fill(self):
        data = b'time,pid,value,unit\n0,R,100,kPa(a)\n0.1,A,90,kPa(a)\n0.2,R,150,kPa(a)\n1,R,180,kPa(a)\n1.2,A,170,kPa(a)\n4,A,90,kPa(a)\n'
        s = t.parse_csv(data)
        paired = t.pair_signals(s, 'R', 'A', 0.25)
        self.assertEqual(paired['matched_count'], 2)
        self.assertEqual(paired['unmatched_requested'], 1)
        self.assertEqual(paired['unmatched_actual'], 1)
        self.assertEqual(paired['mean_delta'], -10)
        self.assertIsNone(paired['diagnostic_conclusion'])
        self.assertEqual(len({x['time_actual_s'] for x in paired['pairs']}), 2)

    def test_pairing_many_identical_timestamps_stays_one_to_one(self):
        data = b'time,pid,value,unit\n' + b'0,R,100,kPa(a)\n' * 3000 + b'0,A,90,kPa(a)\n' * 3000
        s = t.parse_csv(data)
        paired = t.pair_signals(s, 'R', 'A', 0)
        self.assertEqual(paired['matched_count'], 3000)
        self.assertEqual(paired['mean_delta'], -10)
        self.assertEqual(paired['unmatched_actual'], 0)

    def test_pairing_same_signal_rejected(self):
        s = t.parse_csv(b'time,P [kPa(a)]\n0,100\n1,110\n')
        with self.assertRaisesRegex(t.TelemetryError, "distinti"):
            t.pair_signals(s, 'P [kPa(a)]', 'P [kPa(a)]')

    def test_absolute_relative_pairing_blocked(self):
        s = t.parse_csv(b'time,P [kPa(a)],Q [bar(g)]\n0,200,1\n')
        with self.assertRaises(t.TelemetryError):
            t.pair_signals(s, 'P [kPa(a)]', 'Q [bar(g)]')

    def test_csv_formula_strings_escaped_numeric_values_remain_numeric(self):
        s = t.parse_csv(b'time,pid,value,unit\n0,=CMD(),-1,kPa\n')
        text = t.normalized_csv(s)
        row = list(csv.DictReader(io.StringIO(text)))[0]
        self.assertEqual(row['signal'], "'=CMD()")
        self.assertEqual(row['value'], '-1.0')
        self.assertEqual(row['raw_value'], "'-1")

    def test_demo_label_never_implicit(self):
        data = b'time,RPM [rpm]\n0,800\n'
        demo = t.parse_csv(data, source_kind='demo')
        imported = t.parse_csv(data, filename='demo.csv')
        self.assertEqual(demo['source']['kind'], 'demo')
        self.assertEqual(imported['source']['kind'], 'imported')
        self.assertIn('DATI SINTETICI', demo['warnings'][0])

    def test_headers_mapping_and_empty_rejected(self):
        cases = [b'', b'time,x,x\n0,1,2\n', b'date,x\n0,1\n', b'time,x\nwrong,NaN\n', b'time,x\n0,\x00\n']
        for data in cases:
            with self.subTest(data=data), self.assertRaises(t.TelemetryError):
                t.parse_csv(data, mapping={'delimiter': ','})
        with self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,x\n0,1\n', mapping={'signals': {'missing': {}}})
        with self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,x\n0,1\n', mapping={'made_up': True})

    def test_size_row_and_sample_limits(self):
        with patch.object(t, 'MAX_BYTES', 5), self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,x\n0,1\n')
        with patch.object(t, 'MAX_ROWS', 1), self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,x\n0,1\n1,2\n')
        with patch.object(t, 'MAX_SAMPLES', 1), self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,x,y\n0,1,2\n')

    def test_unknown_text_signal_preserved_name_no_interpretation(self):
        s = t.parse_csv(b'time,pid,value,unit\n0,Custom BMW thing,7,counts\n')
        self.assertEqual(s['signals'][0]['key'], 'Custom BMW thing')
        self.assertEqual(s['signals'][0]['unit'], 'counts')
        self.assertIsNone(s.get('diagnosis'))

    def test_explicit_column_mapping_and_ignore(self):
        s = t.parse_csv(b'Clock;Speed;Note\n0;1000;abc\n1;1200;def\n', mapping={
            'time_column': 'Clock', 'signals': {'Speed': {'key': 'rpm', 'unit': 'rpm'}, 'Note': {'ignore': True}}})
        self.assertEqual(s['quality']['ignored_values'], 2)
        self.assertEqual(s['signals'][0]['key'], 'rpm')
        self.assertEqual(s['summary']['rpm']['mean'], 1100)

    def test_import_config_is_complete_and_independent_snapshot(self):
        mapping = {
            'format': 'wide', 'time_column': 'Clock', 'time_unit': 'ms',
            'decimal': ',', 'delimiter': ';',
            'signals': {
                'Pressure': {'key': 'map', 'unit': 'bar', 'pressure_basis': 'absolute'},
                'Note': {'ignore': True},
            },
        }
        s = t.parse_csv(b'Clock;Pressure;Note\n1000;1,1;memo\n', mapping=mapping)
        mapping['signals']['Pressure']['unit'] = 'psi'
        mapping['signals']['Note']['ignore'] = False
        mapping['delimiter'] = ','
        config = json.loads(json.dumps(s['import_config']))
        self.assertEqual(config['schema_version'], 1)
        self.assertTrue(config['mapping_was_supplied'])
        self.assertEqual(config['explicit_mapping']['signals']['Pressure']['unit'], 'bar')
        self.assertTrue(config['explicit_mapping']['signals']['Note']['ignore'])
        self.assertEqual(config['resolved']['delimiter'], ';')
        self.assertEqual(config['resolved']['decimal'], ',')
        self.assertEqual(config['resolved']['time_unit'], 'ms')
        self.assertEqual(config['columns']['time'], 'Clock')
        self.assertEqual(config['columns']['headers'], ['Clock', 'Pressure', 'Note'])
        self.assertIsNone(config['columns']['signal'])
        self.assertAlmostEqual(s['samples'][0]['value'], 110)
        auto = t.parse_csv(b'time,pid,value,units\n0,RPM,800,rpm\n')['import_config']
        self.assertFalse(auto['mapping_was_supplied'])
        self.assertEqual(auto['explicit_mapping'], {})
        self.assertEqual(auto['columns']['signal'], 'pid')
        self.assertEqual(auto['columns']['value'], 'value')
        self.assertEqual(auto['columns']['unit'], 'units')
        self.assertEqual(auto['resolved']['format'], 'long')
        self.assertEqual(auto['resolved']['time_kind_detected'], 'elapsed')

    def test_compare_sessions_descriptive_and_unit_guard(self):
        a = t.parse_csv(b'time,RPM [rpm]\n0,1000\n1,1200\n', filename='a.csv')
        b = t.parse_csv(b'time,RPM [rpm]\n0,1200\n1,1400\n', filename='b.csv')
        result = t.compare_sessions(a, b)
        self.assertEqual(result['signals'][0]['mean_delta'], 200)
        self.assertIn('nessuna equivalenza', result['note'])

    def test_compare_demo_imported_provenance_survives_json_export(self):
        data = b'time,RPM [rpm]\n0,1000\n1,1200\n'
        demo = t.parse_csv(data, filename='demo.csv', source_kind='demo')
        imported = t.parse_csv(data, filename='real_claimed.csv', source_kind='imported')
        result = json.loads(json.dumps(t.compare_sessions(demo, imported), allow_nan=False))
        self.assertEqual(result['source_kind_a'], 'demo')
        self.assertEqual(result['source_kind_b'], 'imported')
        self.assertTrue(result['mixed_demo_imported'])
        self.assertIn('CONFRONTO DEMO/IMPORTATO', result['warnings'][0])
        self.assertIn('sintetici', result['note'])
        reverse = t.compare_sessions(imported, demo)
        self.assertTrue(reverse['mixed_demo_imported'])
        self.assertEqual(reverse['source_kind_b'], 'demo')
        both = t.compare_sessions(demo, demo)
        self.assertFalse(both['mixed_demo_imported'])
        self.assertIn('DATI DEMO', both['note'])

    def test_long_signal_count_limit_including_unit_variants(self):
        with patch.object(t, 'MAX_SIGNALS', 2):
            data = b'time,pid,value,unit\n0,A,1,rpm\n0,B,2,rpm\n0,C,3,rpm\n'
            with self.assertRaisesRegex(t.TelemetryError, '2 segnali distinti'):
                t.parse_csv(data)
            variants = b'time,pid,value,unit\n0,A,1,rpm\n0,A,2,V\n0,A,3,kPa\n'
            with self.assertRaisesRegex(t.TelemetryError, '2 segnali distinti'):
                t.parse_csv(variants)

    def test_malformed_csv_quote_rejected(self):
        with self.assertRaises(t.TelemetryError):
            t.parse_csv(b'time,x\n0,"unclosed\n', mapping={'delimiter': ','})

    def test_strict_json_finite_with_extreme_values(self):
        s = t.parse_csv(b'time,RPM [rpm]\n0,800\n1,1e308\n2,inf\n3,-inf\n', mapping={'delimiter': ','})
        self.assertEqual(s['quality']['invalid_values'], 3)
        json.dumps(s, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
