import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from scripts import backup


def test_cli_failure_reports_only_exception_class_and_preserves_failure(monkeypatch):
    async def scenario():
        monkeypatch.setattr(backup,'create_backup',AsyncMock(side_effect=ValueError('SECRET FILE BODY DSN')))
        report=AsyncMock()
        monkeypatch.setattr(backup,'report_backup_result',report)
        with pytest.raises(ValueError):await backup.backup_with_reporting('private-dsn','private-file')
        report.assert_awaited_once_with('private-dsn','ValueError')
    asyncio.run(scenario())


def test_cli_success_resolves_after_snapshot(monkeypatch):
    async def scenario():
        create=AsyncMock(return_value={'tables':{}})
        report=AsyncMock()
        monkeypatch.setattr(backup,'create_backup',create)
        monkeypatch.setattr(backup,'report_backup_result',report)
        assert await backup.backup_with_reporting('dsn','file')=={'tables':{}}
        report.assert_awaited_once_with('dsn')
    asyncio.run(scenario())


def test_report_is_bounded_and_swallows_database_unavailability(monkeypatch):
    async def scenario():
        connect=AsyncMock(side_effect=OSError('SECRET CONNECTION STRING'))
        monkeypatch.setattr(backup.asyncpg,'connect',connect)
        await backup.report_backup_result('dsn','ValueError')
        connect.assert_awaited_once_with('dsn',timeout=2,command_timeout=1)
    asyncio.run(scenario())


def test_report_deduplicates_and_resolves_using_separate_connection(monkeypatch):
    class Transaction:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
    async def scenario():
        conn=SimpleNamespace(transaction=Transaction,fetchval=AsyncMock(return_value=True),execute=AsyncMock(),close=AsyncMock())
        monkeypatch.setattr(backup.asyncpg,'connect',AsyncMock(return_value=conn))
        await backup.report_backup_result('dsn','PermissionError')
        assert 'NOT EXISTS' in conn.execute.call_args.args[0]
        assert conn.execute.call_args.args[1]=='PermissionError'
        await backup.report_backup_result('dsn')
        assert 'resolved_at=now()' in conn.execute.call_args.args[0]
        assert conn.close.await_count==2
    asyncio.run(scenario())
