"""One-time setup must preserve unrelated config and make recoverable edits."""
from pathlib import Path
import tempfile
import tomllib
import unittest

from scripts.configure_codex_network import install, plan, set_value


class NetworkSetupTests(unittest.TestCase):
    def test_existing_settings_comments_and_provider_secrets_are_preserved(self):
        old = '# keep comment\nmodel="configured-model"\n[plugins.sample]\nsecret="fixture-only"\n'
        updated = set_value(old, (), 'sandbox_mode', 'workspace-write')
        updated = set_value(updated, ('sandbox_workspace_write',), 'network_access', True)
        self.assertIn('# keep comment', updated)
        data = tomllib.loads(updated)
        self.assertEqual(data['plugins']['sample']['secret'], 'fixture-only')
        self.assertEqual(data['model'], 'configured-model')
        self.assertTrue(data['sandbox_workspace_write']['network_access'])

    def test_install_is_idempotent_backs_up_original_and_scopes_trust_to_project(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            home=root/'config-home';home.mkdir()
            original='# original\napproval_policy="on-request"\nmodel="keep-me"\n'
            (home/'config.toml').write_text(original)
            workspace=root/'workspace';repo=workspace/'InspectBeforeBuy';repo.mkdir(parents=True)
            changes=plan(repo,workspace,home)
            self.assertFalse((repo/'.codex/config.toml').exists())
            written=install(changes)
            self.assertEqual(len(written),3)
            global_change=next(row for row in written if row['path']==str(home/'config.toml'))
            self.assertEqual(Path(global_change['backup']).read_text(), original)
            global_values=tomllib.loads((home/'config.toml').read_text())
            self.assertEqual(global_values['model'],'keep-me')
            self.assertNotIn('sandbox_workspace_write',global_values)
            self.assertEqual(set(global_values['projects']),{str(workspace.resolve()),str(repo.resolve())})
            for target in (repo,workspace):
                config=tomllib.loads((target/'.codex/config.toml').read_text())
                self.assertEqual(config['sandbox_mode'],'workspace-write')
                self.assertTrue(config['sandbox_workspace_write']['network_access'])
            self.assertEqual(install(plan(repo,workspace,home)),[])

    def test_plan_rejects_incompatible_existing_permission_profile_without_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);workspace=root/'workspace';repo=workspace/'repo'
            (repo/'.codex').mkdir(parents=True)
            path=repo/'.codex/config.toml';path.write_text('default_permissions="existing-profile"\n')
            with self.assertRaisesRegex(ValueError,'existing_permission_profile'):
                plan(repo,workspace,root/'config-home')
            self.assertEqual(path.read_text(),'default_permissions="existing-profile"\n')
            self.assertFalse((workspace/'.codex/config.toml').exists())

    def test_config_changed_after_plan_prevents_all_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);workspace=root/'workspace';repo=workspace/'repo';repo.mkdir(parents=True)
            home=root/'home';home.mkdir();path=home/'config.toml';path.write_text('model="one"\n')
            changes=plan(repo,workspace,home)
            path.write_text('model="two"\n')
            with self.assertRaisesRegex(ValueError,'config_changed_since_preview'):
                install(changes)
            self.assertFalse((repo/'.codex/config.toml').exists())


if __name__=='__main__':
    unittest.main()
