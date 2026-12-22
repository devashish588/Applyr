"""Resumes uploaded before sign-in go to the account on a single-user install."""
from core.services.master_resume_service import MasterResumeService


class FakeConn:
    def __init__(self, users, owned):
        self.users, self.owned, self.sql, self.committed = users, owned, [], False

    def cursor(self, *a, **k):
        conn = self

        class Cur:
            rowcount = 0
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def execute(self, sql, params=None):
                conn.sql.append(sql)
                self._sql = sql
                if sql.startswith("UPDATE"):
                    self.rowcount = 2
            def fetchall(self): return [(u,) for u in conn.users[:2]]
            def fetchone(self): return (1,) if conn.owned else None
        return Cur()

    def commit(self): self.committed = True
    def rollback(self): pass


def test_only_account_claims_unowned_resumes():
    c = FakeConn(users=[6], owned=False)
    assert MasterResumeService._claim_unowned(c, 6) is True
    assert any(s.startswith("UPDATE resumes SET user_id") for s in c.sql) and c.committed


def test_no_claim_with_several_accounts_or_own_resumes():
    for c in (FakeConn(users=[6, 7], owned=False), FakeConn(users=[6], owned=True)):
        assert MasterResumeService._claim_unowned(c, 6) is False
        assert not any(s.startswith("UPDATE") for s in c.sql)
