import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from publish import get_long_summary_md, get_short_summary, get_digest_from_stats, get_stats_from_digest
from publish.github_action import GithubAction
from publish.unittestresults import get_stats_delta
from publish_test_results import get_settings, main


class TestDurationSource(TestCase):
    def options(self, path, **extra):
        event_path = Path(path, 'event.json')
        event_path.write_text(json.dumps({}), encoding='utf-8')
        return dict(
            GITHUB_TOKEN='placeholder', GITHUB_EVENT_PATH=str(event_path),
            GITHUB_EVENT_NAME='push', GITHUB_REPOSITORY='example/project',
            GITHUB_SHA='commit', FILES=str(Path(path, 'result.xml')), **extra
        )

    def publish(self, path, times=('2.5', '5.5'), **extra):
        cases = ''.join(
            f'<testcase classname="Demo" name="test{i}"'
            + (f' time="{time}"' if time is not None else '') + '/>'
            for i, time in enumerate(times)
        )
        Path(path, 'result.xml').write_text(
            f'<testsuite name="Demo" tests="{len(times)}" errors="0" failures="0" skipped="0" time="60">'
            + cases + '</testsuite>', encoding='utf-8'
        )
        gha = MagicMock()
        settings = get_settings(self.options(path, **extra), gha)
        with patch('publish_test_results.get_github'), patch('publish.publisher.Publisher.publish') as send:
            main(settings, gha)
        send.assert_called_once()
        stats, _, conclusion = send.call_args.args
        self.assertEqual('success', conclusion)
        return stats

    def test_opt_in_uses_testcase_totals_instead_of_suite_time(self):
        with TemporaryDirectory() as path:
            default = self.publish(path)
            actual = self.publish(path, INPUT_DURATION_SOURCE='testcase')
        self.assertEqual(60, default.duration)
        self.assertEqual(8, actual.duration)
        self.assertEqual((default.tests, default.tests_succ), (actual.tests, actual.tests_succ))
        self.assertEqual('All 2 tests pass in 1m 0s', get_short_summary(default))
        self.assertEqual('All 2 tests pass in 8s (testcase total)', get_short_summary(actual))
        self.assertIn('8s ⏱️ (testcase total)', get_long_summary_md(actual))
        self.assertEqual('testcase', get_stats_from_digest(get_digest_from_stats(actual)).duration_source)
        self.assertNotIn('duration_source', default.to_dict())

    def test_delta_only_compares_compatible_time_sources(self):
        with TemporaryDirectory() as path:
            default = self.publish(path)
            actual = self.publish(path, DURATION_SOURCE='testcase')
            before = self.publish(path, ('2', '3'), DURATION_SOURCE='testcase')
        self.assertEqual({'duration': 8}, get_stats_delta(actual, default, 'base').duration)
        self.assertEqual({'duration': 60}, get_stats_delta(default, actual, 'base').duration)
        self.assertEqual({'duration': 8, 'delta': 3}, get_stats_delta(actual, before, 'base').duration)

    def test_missing_times_are_not_reported_as_zero(self):
        with TemporaryDirectory() as path:
            missing = self.publish(path, (None, None), DURATION_SOURCE='testcase')
            zero = self.publish(path, ('0', None), DURATION_SOURCE='testcase')
        self.assertIsNone(missing.duration)
        self.assertEqual(0, zero.duration)
        self.assertIn('N/A ⏱️ (testcase total)', get_long_summary_md(missing))

    def test_case_time_respects_milliseconds(self):
        with TemporaryDirectory() as path:
            actual = self.publish(path, ('2500', '5500'), DURATION_SOURCE='testcase', TIME_UNIT='milliseconds')
        self.assertEqual(8, actual.duration)

    def test_case_time_requires_testcase_collection(self):
        with TemporaryDirectory() as path, self.assertRaisesRegex(RuntimeError, 'IGNORE_RUNS'):
            get_settings(self.options(path, DURATION_SOURCE='testcase', IGNORE_RUNS='true'), MagicMock())

    def test_case_time_has_same_source_in_job_summary_and_json(self):
        with TemporaryDirectory() as path:
            result_path = Path(path, 'result.xml')
            result_path.write_text(
                '<testsuite name="Demo" tests="2" errors="0" failures="0" skipped="0" time="60">'
                '<testcase classname="Demo" name="repeat" time="2.5"/>'
                '<testcase classname="Demo" name="repeat" time="5.5"/>'
                '</testsuite>', encoding='utf-8'
            )
            summary_path = Path(path, 'summary.md')
            output_path = Path(path, 'output')
            json_path = Path(path, 'result.json')
            gha = GithubAction(file=io.StringIO())
            settings = get_settings(self.options(
                path, INPUT_DURATION_SOURCE='testcase', CHECK_RUN='false', COMMENT_MODE='off',
                JSON_FILE=str(json_path),
            ), gha)
            with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary_path), GITHUB_OUTPUT=str(output_path)), \
                    patch('publish_test_results.get_github'):
                main(settings, gha)

            self.assertIn('8s ⏱️ (testcase total)', summary_path.read_text(encoding='utf-8'))
            stats = json.loads(json_path.read_text(encoding='utf-8'))['stats']
            self.assertEqual((8, 'testcase', 1, 2),
                             (stats['duration'], stats['duration_source'], stats['tests'], stats['runs']))
            output = json.loads(output_path.read_text(encoding='utf-8').split('=', 1)[1])
            self.assertEqual(8, output['stats']['duration'])
