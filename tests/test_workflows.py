import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    # BaseLoader preserves GitHub's `on` key instead of YAML 1.1's boolean coercion.
    return yaml.load((ROOT / '.github' / 'workflows' / name).read_text(), Loader=yaml.BaseLoader)


class WorkflowContractTests(unittest.TestCase):
    def test_weekly_refresh_runs_on_main_and_publishes_only_fresh_data(self):
        data = workflow('refresh-data.yml')
        self.assertEqual(data['on']['schedule'][0]['cron'], '17 07 * * *')
        self.assertEqual(data['jobs']['refresh']['if'], "github.ref == 'refs/heads/main'")
        steps = data['jobs']['refresh']['steps']
        for name in ('Build static site', 'Validate publishable research snapshot', 'Publish gh-pages branch'):
            step = next(step for step in steps if step.get('name') == name)
            self.assertEqual(step['if'], "(steps.batch.outputs.profile_skip == 'true' || steps.refresh.outputs.outcome == 'fresh') && steps.research.outcome == 'success'")

    def test_retry_checkpoint_only_contains_raw_data_and_deferral_cannot_publish(self):
        steps = {step.get('name'): step for step in workflow('refresh-data.yml')['jobs']['refresh']['steps']}
        restore, save = (steps[name] for name in ('Restore completed topic data', 'Save completed topic data'))
        self.assertEqual(restore['with']['path'], '.atlas-refresh-checkpoint')
        self.assertEqual(save['with']['path'], restore['with']['path'])
        self.assertIn('steps.batch.outputs.id', restore['with']['restore-keys'])
        self.assertIn('github.run_attempt', restore['with']['key'])
        self.assertIn('exit 1', steps['Mark refresh deferred']['run'])
        self.assertIn('--require-complete-config', steps['Refresh and validate data']['run'])
        self.assertIn('src.corpus.weekly', steps['Refresh main research corpus and annual trends']['run'])
        self.assertIn('research-manifest.json', steps['Identify refresh batch']['run'])
        self.assertIn('src.corpus.verify_publication', steps['Verify live Pages release']['run'])
        ordered = list(steps)
        self.assertLess(ordered.index('Refresh main research corpus and annual trends'), ordered.index('Save completed topic data'))
        self.assertLess(ordered.index('Publish gh-pages branch'), ordered.index('Verify live Pages release'))

    def test_deployment_is_main_only_and_checks_built_snapshot(self):
        data = workflow('deploy.yml')
        self.assertEqual(data['on']['push']['branches'], ['main'])
        self.assertEqual(data['jobs']['deploy']['if'], "github.ref == 'refs/heads/main'")
        self.assertIn('src.corpus.preserve_research', next(step['run'] for step in data['jobs']['deploy']['steps'] if step.get('name') == 'Preserve latest published data'))
        self.assertIn('Validate publishable research snapshot',
                      {step.get('name') for step in data['jobs']['deploy']['steps']})

    def test_backfill_is_manual_and_develop_only(self):
        data = workflow('research-corpus.yml')
        self.assertIn('workflow_dispatch', data['on'])
        self.assertNotIn('schedule', data['on'])
        self.assertEqual(data['jobs']['backfill']['if'], "github.ref == 'refs/heads/develop'")


if __name__ == '__main__':
    unittest.main()
