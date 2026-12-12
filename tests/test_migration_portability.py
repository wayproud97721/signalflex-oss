import hashlib
import pytest
from signalflex.migrate import migration_checksums
from scripts.backup_common import verified_migrations


def test_lf_crlf_migration_and_archive_compatibility(tmp_path):
    lf=b'SELECT 1;\nSELECT 2;\n'
    crlf=lf.replace(b'\n',b'\r\n')
    assert migration_checksums(lf)==migration_checksums(crlf)
    for local in (lf,crlf):
        (tmp_path/'001_test.sql').write_bytes(local)
        for historical in (lf,crlf):
            verified_migrations({'migrations':[{'version':'001_test.sql','checksum':hashlib.sha256(historical).hexdigest()}]},tmp_path)
        with pytest.raises(ValueError):
            verified_migrations({'migrations':[{'version':'001_test.sql','checksum':hashlib.sha256(b'SELECT 3;\n').hexdigest()}]},tmp_path)
