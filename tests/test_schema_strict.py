import json
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))

from kerno import hookconfig  # noqa: E402


def load(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return json.load(fh)


class StrictSchemaTest(unittest.TestCase):
    def test_shipped_hooks_json_is_valid(self):
        self.assertEqual(hookconfig.validate(load("hooks", "hooks.json")), [])

    def test_rendered_settings_are_valid_and_plain_string_commands(self):
        config = hookconfig.render("C:\\Python312\\python.exe", os.path.join(ROOT, "bin", "kerno_hook.py"))
        self.assertEqual(hookconfig.validate(config), [])
        command = config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIsInstance(command, str)
        self.assertNotIn("\\", command)                      # Git Bash treats backslash as an escape character
        self.assertIn(" -I -S ", command)

    def test_the_v150_events_are_plain_command_handlers_in_both_forms(self):
        for config in (hookconfig.render(profile="strict"), load("hooks", "hooks.json")):
            for event, argument in (("Stop", "stop"), ("SubagentStart", "subagent-start"), ("PostCompact", "post-compact")):
                (group,) = config["hooks"][event]
                self.assertEqual(set(group), {"hooks"}, event)                 # no matcher: every stop, every agent type, both triggers
                (handler,) = group["hooks"]
                self.assertEqual(set(handler), {"type", "command", "timeout"}, event)
                self.assertIn(" " + argument, handler["command"])
            self.assertEqual(hookconfig.validate(config), [])

    def test_validator_rejects_the_known_startup_warning_shapes(self):
        good = hookconfig.render()
        cases = {
            "decorative top-level key": dict(good, **{"$schema": "x"}),
            "unknown handler key": {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "x", "id": "k"}]}]}},
            "unknown group key": {"hooks": {"PreToolUse": [{"description": "d", "hooks": [{"type": "command", "command": "x"}]}]}},
            "argv array command": {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": ["python", "x"]}]}]}},
            "non-command type": {"hooks": {"PreToolUse": [{"hooks": [{"type": "prompt", "command": "x"}]}]}},
            "empty event": {"hooks": {"PreToolUse": []}},
            "no handlers": {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}},
        }
        for name, bad in cases.items():
            self.assertTrue(hookconfig.validate(bad), name)

    def test_json_schema_file_matches_the_python_constants(self):
        schema = load("schemas", "hooks.strict.schema.json")
        group = schema["properties"]["hooks"]["additionalProperties"]["items"]
        handler = group["properties"]["hooks"]["items"]
        self.assertEqual(set(handler["properties"]), set(hookconfig.COMMAND_HANDLER_KEYS))
        self.assertEqual(set(group["properties"]), set(hookconfig.MATCHER_GROUP_KEYS))
        self.assertEqual(set(schema["properties"]), set(hookconfig.TOP_LEVEL_KEYS))
        for node in (schema, group, handler):
            self.assertIs(node["additionalProperties"], False)

    def test_plugin_manifest_has_no_hooks_field(self):
        manifest = load(".claude-plugin", "plugin.json")
        self.assertNotIn("hooks", manifest)                  # standard hooks/hooks.json would be double-loaded
        self.assertEqual(manifest["name"], "kerno")


if __name__ == "__main__":
    unittest.main()
