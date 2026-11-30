import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from kerno.shield import redactor  # noqa: E402

# Fake secrets are assembled at runtime so secret scanners never see a real-looking literal in the repo.
FAKES = {
    "openai": "sk-" + "a1B2c3D4" * 4,
    "google": "AIza" + "Sy" + "x" * 30,
    "github": "ghp_" + "Ab12" * 8,
    "github_pat": "github_pat_" + "Cd34" * 8,
    "groq": "gsk_" + "Ef56" * 6,
    "aws": "AKIA" + "ABCDEFGH12345678",
    "slack": "xoxb-" + "1234567890-abcdefghij",
    "jwt": "eyJ" + "hbGciOiJI" + "." + "eyJzdWIiOiIx" + "." + "SflKxwRJSMeKKF2Q",
    "telegram": "123456789:" + "A" * 35,
}


class RedactorTest(unittest.TestCase):
    def test_pattern_count_is_what_the_docs_claim(self):
        self.assertEqual(redactor.PATTERN_COUNT, 14)

    def test_each_whole_token_is_masked(self):
        for name, secret in FAKES.items():
            out = redactor.redact("value is %s end" % secret)
            self.assertNotIn(secret, out, name)
            self.assertIn(redactor.MASK, out, name)

    def test_private_key_block(self):
        text = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEabc\n-----END RSA PRIVATE KEY-----\nafter"      # split so `kerno verify` does not flag this fixture
        out = redactor.redact(text)
        self.assertNotIn("MIIEabc", out)
        self.assertIn("after", out)

    def test_key_value_shapes_keep_the_key_name(self):
        for text in ("Authorization: Bearer abcdefghijklmnop12345", "DATABASE_URL=postgres://user:hunter2pass@db/x",
                     "password = 'correcthorse'", "export STRIPE_SECRET_KEY=whsec_abc123def", 'api_key: "zzzzzzzzzz"'):
            self.assertIn(redactor.MASK, redactor.redact(text), text)
        self.assertIn("password", redactor.redact("password = 'correcthorse'"))
        self.assertIn("postgres://user:", redactor.redact("postgres://user:hunter2pass@db/x"))

    def test_ordinary_text_untouched(self):
        for text in ("def add(a, b): return a + b", "token_count = len(tokens)", "see https://example.com/path?x=1", "KeyError: 'name'"):
            self.assertEqual(redactor.redact(text), text, text)

    def test_idempotent(self):
        once = redactor.redact("password=abcdef1234")
        self.assertEqual(redactor.redact(once), once)

    def test_secret_file_names(self):
        for yes in (".env", "config/.env.production", "C:\\proj\\.env", "id_rsa", "keys/server.pem", "credentials.json", "~/.netrc", "id_ed25519"):
            self.assertTrue(redactor.mentions_secret_file(" " + yes), yes)
        for no in (".env.example", ".env.sample", ".env.template", "environment.py", "keyboard.js", "README.md", "monkey.txt"):
            self.assertFalse(redactor.mentions_secret_file(" " + no), no)


if __name__ == "__main__":
    unittest.main()
