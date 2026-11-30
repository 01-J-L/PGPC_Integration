"""Round 4 (Phase 4): student numbers stay unique and gap-free under concurrent generation.

Twelve threads, each in its own transaction on its own connection, ask for a permanent
student number at the same time (as twelve registrars finalizing check-ins at once would).
The row lock on system_settings.last_sequence_number must serialize them.
"""
import threading

from conftest import _raw_conn, DB_NAME


def test_concurrent_student_numbers_are_unique_and_sequential(dbx):
    from website.auth import _generate_student_id
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('current_enrollment_year','2026') "
          "ON DUPLICATE KEY UPDATE setting_value='2026'")
    dbx.x("INSERT INTO system_settings (setting_key, setting_value) VALUES ('last_sequence_number','500') "
          "ON DUPLICATE KEY UPDATE setting_value='500'")
    ids, errors = [], []
    barrier = threading.Barrier(12)

    def worker():
        conn = _raw_conn(DB_NAME)
        conn.autocommit = False
        cur = conn.cursor(dictionary=True)
        try:
            barrier.wait()
            conn.start_transaction()
            new_id = _generate_student_id(cur)
            conn.commit()
            ids.append(new_id)
        except Exception as e:          # pragma: no cover - reported below
            conn.rollback()
            errors.append(repr(e))
        finally:
            cur.close()
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len(ids) == len(set(ids)) == 12, ids
    assert sorted(ids) == ['P2026%05d' % n for n in range(501, 513)]
    assert dbx.one("SELECT setting_value v FROM system_settings WHERE setting_key='last_sequence_number'")['v'] == '512'
