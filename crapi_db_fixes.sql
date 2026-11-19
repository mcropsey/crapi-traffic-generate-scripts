-- crAPI database fixes, re-applied by crapi_reinit_seed.sh after every re-initialize.
-- Safe to run repeatedly. Run inside the crAPI Postgres container (DB "crapi"):
--   ssh <crapi-host> 'sudo podman exec -i postgresdb sh -c "psql -U \$POSTGRES_USER -d crapi"' < crapi_db_fixes.sql
--
-- WHY: crAPI has two services inserting into user_login/user_details with
-- different ID strategies. The Java identity service (user signup) takes IDs
-- from user_login_id_seq / user_details_id_seq; the Python workshop service
-- (POST /workshop/api/mechanic/signup) writes IDs itself and never advances
-- those sequences. After any burst of mechanic signups (AT scans, traffic
-- warmup, workshop students) user signup fails with
--   duplicate key value violates unique constraint "user_login_pkey"
-- These triggers keep each sequence >= max(id), so that can't happen.
--
-- To remove:
--   DROP TRIGGER trg_sync_user_login_id_seq ON user_login;
--   DROP TRIGGER trg_sync_user_details_id_seq ON user_details;
--   DROP FUNCTION crapi_sync_id_seq();

\set ON_ERROR_STOP on

CREATE OR REPLACE FUNCTION crapi_sync_id_seq() RETURNS trigger AS $$
DECLARE seq text := TG_ARGV[0];
BEGIN
  IF NEW.id > (SELECT last_value FROM pg_sequences WHERE schemaname='public' AND sequencename=seq) THEN
    PERFORM setval('public.' || seq, NEW.id);
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_sync_user_login_id_seq ON user_login;
CREATE TRIGGER trg_sync_user_login_id_seq AFTER INSERT ON user_login
  FOR EACH ROW EXECUTE FUNCTION crapi_sync_id_seq('user_login_id_seq');

DROP TRIGGER IF EXISTS trg_sync_user_details_id_seq ON user_details;
CREATE TRIGGER trg_sync_user_details_id_seq AFTER INSERT ON user_details
  FOR EACH ROW EXECUTE FUNCTION crapi_sync_id_seq('user_details_id_seq');

-- Catch the sequences up with anything inserted before the triggers existed.
SELECT setval('user_login_id_seq',  GREATEST((SELECT max(id) FROM user_login),  (SELECT last_value FROM user_login_id_seq)));
SELECT setval('user_details_id_seq', GREATEST((SELECT max(id) FROM user_details), (SELECT last_value FROM user_details_id_seq)));
