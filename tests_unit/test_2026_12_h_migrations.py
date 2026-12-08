"""Round H migrations: numbered from 0033, new tables and INSERT IGNORE only, each with a guarded rollback."""
import re


def test_round_h_migrations_are_additive():
    from website.schema_migrations import MIGRATIONS, formula_seed_sql, model_table_ddl
    new = [m for m in MIGRATIONS if m['id'] >= '0033']
    assert [m['id'][:4] for m in new] == ['%04d' % n for n in range(33, 33 + len(new))]
    tables = []
    for m in new:
        assert 'build' in m and not m.get('steps') and m['rollback_guard'], m['id']
        for sql in m['rollback']:
            tables += re.findall(r'^DROP TABLE IF EXISTS `(\w+)`$', sql)
    ddl = model_table_ddl(tables)
    assert len(ddl) == len(tables) == len(set(tables))
    for _, create, indexes in ddl:
        assert create.startswith('CREATE TABLE IF NOT EXISTS') and all(i.startswith('CREATE INDEX') for i in indexes)
    assert formula_seed_sql().startswith('INSERT IGNORE INTO grading_formulas')


def test_setting_keys_and_audit_actions_fit_their_columns():
    import glob
    import os
    from website import feature_flags as ff
    assert all(len(k) <= 50 for k in list(ff.FLAGS) + list(ff.SETTINGS))
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'website')
    for f in glob.glob(root + '/**/*.py', recursive=True):
        for a in re.findall(r"""(?:audit|_audit)\((?:cur, )?'([a-z_]+)'""", open(f, encoding='utf-8').read()):
            assert len(a) <= 40, (f, a)
