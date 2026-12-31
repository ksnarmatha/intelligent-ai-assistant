import unittest
from unittest.mock import patch

from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool, QueuePool

with patch.dict(
    "os.environ",
    {"DATABASE_URL": "postgresql://test-user:test-password@localhost/test-database"},
):
    from app.database import _create_engine, _database_url_from_env


class DatabaseConfigurationTests(unittest.TestCase):
    def test_vercel_requires_database_url(self):
        with self.assertRaisesRegex(
            RuntimeError, "DATABASE_URL is required when VERCEL=1"
        ):
            _database_url_from_env({"VERCEL": "1"})

    def test_vercel_rejects_legacy_database_configuration(self):
        environment = {
            "VERCEL": "1",
            "DB_USER": "placeholder-user",
            "DB_PASSWORD": "placeholder-password",
            "DB_HOST": "localhost",
            "DB_NAME": "placeholder-database",
        }

        with self.assertRaisesRegex(
            RuntimeError, "DATABASE_URL is required when VERCEL=1"
        ):
            _database_url_from_env(environment)

    def test_vercel_rejects_database_url_without_sslmode(self):
        with self.assertRaisesRegex(RuntimeError, "must use sslmode"):
            _database_url_from_env(
                {
                    "VERCEL": "1",
                    "DATABASE_URL": "postgresql://db.example.test/app",
                }
            )

    def test_vercel_rejects_insecure_sslmode(self):
        with self.assertRaisesRegex(RuntimeError, "must use sslmode"):
            _database_url_from_env(
                {
                    "VERCEL": "1",
                    "DATABASE_URL": (
                        "postgresql://db.example.test/app?sslmode=disable"
                    ),
                }
            )

    def test_vercel_accepts_secure_sslmodes(self):
        for sslmode in ("require", "verify-ca", "verify-full"):
            with self.subTest(sslmode=sslmode):
                url = _database_url_from_env(
                    {
                        "VERCEL": "1",
                        "DATABASE_URL": (
                            "postgresql://db.example.test/app?sslmode=" + sslmode
                        ),
                    }
                )
                self.assertEqual(url.query["sslmode"], sslmode)

    def test_local_legacy_database_configuration_does_not_force_tls(self):
        url = _database_url_from_env(
            {
                "DB_USER": "placeholder-user",
                "DB_PASSWORD": "placeholder-password",
                "DB_HOST": "localhost",
                "DB_NAME": "placeholder-database",
            }
        )

        self.assertEqual(url.drivername, "postgresql+psycopg2")
        self.assertNotIn("sslmode", url.query)

    def test_supported_postgres_schemes_normalize_to_psycopg2(self):
        for scheme in ("postgres", "postgresql", "postgresql+psycopg2"):
            with self.subTest(scheme=scheme):
                url = _database_url_from_env(
                    {"DATABASE_URL": f"{scheme}://user:password@db.example/app"}
                )

                self.assertEqual(url.drivername, "postgresql+psycopg2")

    def test_neon_pooled_url_uses_psycopg2_and_preserves_ssl_query(self):
        url = _database_url_from_env(
            {
                "DATABASE_URL": (
                    "postgresql://test-user:test-password@"
                    "ep-example-pooler.us-east-2.aws.neon.tech/app"
                    "?sslmode=require"
                )
            }
        )

        self.assertEqual(url.drivername, "postgresql+psycopg2")
        self.assertEqual(url.host, "ep-example-pooler.us-east-2.aws.neon.tech")
        self.assertEqual(url.query["sslmode"], "require")

    def test_legacy_database_variables_remain_supported(self):
        url = _database_url_from_env(
            {
                "DB_USER": "test-user",
                "DB_PASSWORD": "test-password",
                "DB_HOST": "localhost",
                "DB_PORT": "5432",
                "DB_NAME": "test-database",
            }
        )

        self.assertEqual(url.drivername, "postgresql+psycopg2")
        self.assertEqual(url.database, "test-database")

    def test_legacy_credentials_with_special_characters_are_encoded_safely(self):
        username = "user@name"
        password = "p@ss:/%#word"
        url = _database_url_from_env(
            {
                "DB_USER": username,
                "DB_PASSWORD": password,
                "DB_HOST": "localhost",
                "DB_PORT": "5432",
                "DB_NAME": "test-database",
            }
        )

        parsed_url = make_url(url.render_as_string(hide_password=False))
        self.assertEqual(parsed_url.username, username)
        self.assertEqual(parsed_url.password, password)

    def test_legacy_database_port_must_be_between_one_and_65535(self):
        for port in ("not-a-port", "0", "-1", "65536"):
            with (
                self.subTest(port=port),
                self.assertRaisesRegex(RuntimeError, "between 1 and 65535"),
            ):
                _database_url_from_env(
                    {
                        "DB_USER": "test-user",
                        "DB_PASSWORD": "test-password",
                        "DB_HOST": "localhost",
                        "DB_PORT": port,
                        "DB_NAME": "test-database",
                    }
                )

        for port in ("1", "65535"):
            with self.subTest(port=port):
                url = _database_url_from_env(
                    {
                        "DB_USER": "test-user",
                        "DB_PASSWORD": "test-password",
                        "DB_HOST": "localhost",
                        "DB_PORT": port,
                        "DB_NAME": "test-database",
                    }
                )
                self.assertEqual(url.port, int(port))

    def test_invalid_database_url_fails_without_echoing_credentials(self):
        secret = "do-not-log-this-password"
        with self.assertRaisesRegex(RuntimeError, "PostgreSQL") as raised:
            _database_url_from_env(
                {"DATABASE_URL": f"mysql://user:{secret}@db.example/app"}
            )
        self.assertNotIn(secret, str(raised.exception))

    def test_database_url_requires_hostname(self):
        with self.assertRaisesRegex(RuntimeError, "hostname"):
            _database_url_from_env(
                {"DATABASE_URL": "postgresql://test-user:test-password@/app"}
            )

    def test_database_url_requires_database_name(self):
        with self.assertRaisesRegex(RuntimeError, "database name"):
            _database_url_from_env(
                {"DATABASE_URL": "postgresql://test-user:test-password@db.example"}
            )

    def test_malformed_database_url_fails_without_exposing_credentials(self):
        secret = "do-not-show-this"
        with self.assertRaisesRegex(RuntimeError, "valid PostgreSQL URL") as raised:
            _database_url_from_env(
                {
                    "DATABASE_URL": (
                        f"postgresql://user:{secret}@db.example:invalid-port/app"
                    )
                }
            )
        self.assertNotIn(secret, str(raised.exception))

    def test_missing_database_settings_fail_with_names_not_values(self):
        with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
            _database_url_from_env({})

    def test_vercel_uses_null_pool_and_local_engine_keeps_default_pool(self):
        url = URL.create(
            "postgresql+psycopg2",
            username="test-user",
            password="test-password",
            host="localhost",
            database="test-database",
        )

        serverless_engine = _create_engine(url, {"VERCEL": "1"})
        local_engine = _create_engine(url, {})
        try:
            self.assertIsInstance(serverless_engine.pool, NullPool)
            self.assertIsInstance(local_engine.pool, QueuePool)
        finally:
            serverless_engine.dispose()
            local_engine.dispose()


if __name__ == "__main__":
    unittest.main()
