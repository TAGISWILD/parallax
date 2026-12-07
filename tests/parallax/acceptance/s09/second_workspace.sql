-- Add a positive control in workspace B to the Tandem projection fixture.
INSERT INTO principal (id, kind, display_name) VALUES
  ('02000000-0000-4000-8000-000000000015', 'human', 'Projection Reviewer B'),
  ('02000000-0000-4000-8000-000000000016', 'agent', 'Projection Agent');

INSERT INTO membership (workspace_id, principal_id, role) VALUES
  ('02000000-0000-4000-8000-000000000002', '02000000-0000-4000-8000-000000000015', 'admin'),
  ('02000000-0000-4000-8000-000000000001', '02000000-0000-4000-8000-000000000016', 'agent');

INSERT INTO api_token (workspace_id, principal_id, kind, hash, scopes, last_used_at) VALUES
  ('02000000-0000-4000-8000-000000000001', '02000000-0000-4000-8000-000000000016',
   'agent', sha256('s09-agent'), '{parallax:read}', now()),
  ('02000000-0000-4000-8000-000000000001', '02000000-0000-4000-8000-000000000012',
   'web_session', sha256('s09-browser'), '{parallax:read}', now());
UPDATE api_token SET scopes = scopes || '{parallax:review}'
WHERE hash = sha256('s02-projection-bob');

INSERT INTO repo (id, workspace_id, name) VALUES
  ('02000000-0000-4000-8000-000000000022', '02000000-0000-4000-8000-000000000002', 'workspace-b');
INSERT INTO parallax.source_lineage (workspace_id, source_id, repo_id, owner_id) VALUES
  ('02000000-0000-4000-8000-000000000002', '02000000-0000-4000-8000-000000000032',
   '02000000-0000-4000-8000-000000000022', '02000000-0000-4000-8000-000000000014');
INSERT INTO parallax.publication (workspace_id, publication_id, repo_id, source_id, publisher_id)
SELECT workspace_id, '02000000-0000-4000-8000-000000000044', repo_id, source_id, owner_id
FROM parallax.source_lineage WHERE source_id = '02000000-0000-4000-8000-000000000032';
INSERT INTO parallax.publication_revision (workspace_id, publication_id, revision_id, submitted_by, audience, projection)
SELECT workspace_id, publication_id, '02000000-0000-4000-8000-000000000055', publisher_id,
       'team', '{"title":"Different Workspace Record"}'
FROM parallax.publication WHERE publication_id = '02000000-0000-4000-8000-000000000044';
INSERT INTO parallax.audience_grant (workspace_id, publication_id, revision_id, audience, field_name)
SELECT workspace_id, publication_id, revision_id, audience, 'title'
FROM parallax.publication_revision WHERE publication_id = '02000000-0000-4000-8000-000000000044';
INSERT INTO parallax.moderation (workspace_id, publication_id, revision_id, submitted_by, reviewer_id, decision)
SELECT workspace_id, publication_id, revision_id, submitted_by, '02000000-0000-4000-8000-000000000015', 'approve'
FROM parallax.publication_revision WHERE publication_id = '02000000-0000-4000-8000-000000000044';
UPDATE parallax.publication SET current_revision_id = '02000000-0000-4000-8000-000000000055'
WHERE publication_id = '02000000-0000-4000-8000-000000000044';
