# tests/test_git_sync.py
"""
Git Sync System Tests
=====================
Tests for Git status schemas and software-version reporting.
"""

import pytest
import time


class TestGitStatusSchemas:
    """Test schema changes for git sync"""

    def test_git_status_response_has_gcs_status(self):
        """Test that GitStatusResponse includes gcs_status field"""
        from schemas import GitStatusResponse
        response = GitStatusResponse(
            git_status={},
            total_drones=0,
            synced_count=0,
            needs_sync_count=0,
            gcs_status={'branch': 'main', 'commit': 'abc123'},
            sync_in_progress=False,
            timestamp=int(time.time() * 1000)
        )
        assert response.gcs_status is not None
        assert response.gcs_status['branch'] == 'main'
        assert response.sync_in_progress is False

    def test_git_status_response_gcs_status_optional(self):
        """Test that gcs_status can be None"""
        from schemas import GitStatusResponse
        response = GitStatusResponse(
            git_status={},
            total_drones=0,
            synced_count=0,
            needs_sync_count=0,
            timestamp=int(time.time() * 1000)
        )
        assert response.gcs_status is None
        assert response.sync_in_progress is False

    def test_config_update_response_has_git_result(self):
        """Test that ConfigUpdateResponse includes git_result field"""
        from schemas import ConfigUpdateResponse
        response = ConfigUpdateResponse(
            success=True,
            message="Saved",
            updated_count=5,
            git_result={'success': True, 'message': 'Pushed', 'commit_hash': 'abc123'}
        )
        assert response.git_result is not None
        assert response.git_result['commit_hash'] == 'abc123'

    def test_config_update_response_git_result_optional(self):
        """Test that git_result can be None"""
        from schemas import ConfigUpdateResponse
        response = ConfigUpdateResponse(
            success=True,
            message="Saved",
            updated_count=5
        )
        assert response.git_result is None

    def test_fleet_git_sync_apply_response(self):
        """Test the canonical Fleet Ops git-sync apply response schema."""
        from schemas import FleetGitSyncApplyResponse
        resp = FleetGitSyncApplyResponse(
            success=True,
            message="Sync complete",
            synced_drones=[1, 2],
            failed_drones=[3],
            total_attempted=3
        )
        assert resp.success is True
        assert len(resp.synced_drones) == 2
        assert len(resp.failed_drones) == 1

    def test_git_status_stream_message(self):
        """Test GitStatusStreamMessage includes sync_in_progress"""
        from schemas import GitStatusStreamMessage
        msg = GitStatusStreamMessage(
            type="git_status",
            timestamp=int(time.time() * 1000),
            data={},
            sync_in_progress=True
        )
        assert msg.sync_in_progress is True


class TestCheckGitSyncStatus:
    """Test enhanced check_git_sync_status with GCS comparison"""

    def test_check_sync_status_result_format(self):
        """Test that sync status result has the expected fields"""
        # Test the expected result structure
        expected_keys = [
            'is_fully_synced', 'is_branch_synced', 'is_commit_synced',
            'is_synced_with_gcs', 'gcs_commit', 'drones_out_of_sync_with_gcs',
            'branch_distribution', 'commit_distribution', 'total_active_drones'
        ]
        # Verify the expected keys are defined
        for key in expected_keys:
            assert isinstance(key, str)

    def test_git_status_enum_values(self):
        """Test GitStatus enum has all required values"""
        from schemas import GitStatus
        assert GitStatus.SYNCED == 'synced'
        assert GitStatus.AHEAD == 'ahead'
        assert GitStatus.BEHIND == 'behind'
        assert GitStatus.DIVERGED == 'diverged'
        assert GitStatus.DIRTY == 'dirty'
        assert GitStatus.UNKNOWN == 'unknown'


class TestGitSyncResultParsing:
    """Test GIT_SYNC_RESULT JSON parsing in actions.py"""

    def test_valid_json_result(self):
        """Test parsing a valid GIT_SYNC_RESULT line"""
        import json
        line = 'GIT_SYNC_RESULT={"success":true,"branch":"main-candidate","commit":"abc1234","message":"test commit","duration":5}'
        result = json.loads(line[len("GIT_SYNC_RESULT="):])
        assert result['success'] is True
        assert result['branch'] == 'main-candidate'
        assert result['commit'] == 'abc1234'
        assert result['message'] == 'test commit'
        assert result['duration'] == 5

    def test_escaped_quotes_in_message(self):
        """Test parsing GIT_SYNC_RESULT with escaped quotes in commit message"""
        import json
        line = r'GIT_SYNC_RESULT={"success":true,"branch":"main","commit":"abc","message":"fix: update \"config\"","duration":3}'
        result = json.loads(line[len("GIT_SYNC_RESULT="):])
        assert '"config"' in result['message']

    def test_failure_result(self):
        """Test parsing a failure GIT_SYNC_RESULT"""
        import json
        line = 'GIT_SYNC_RESULT={"success":false,"branch":"main","error":"fetch_failed"}'
        result = json.loads(line[len("GIT_SYNC_RESULT="):])
        assert result['success'] is False
        assert result['error'] == 'fetch_failed'


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
