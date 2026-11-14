ALTER TABLE projects
ADD COLUMN IF NOT EXISTS deleted_at DOUBLE PRECISION;

ALTER TABLE projects
DROP CONSTRAINT IF EXISTS projects_deleted_at_valid;

ALTER TABLE projects
ADD CONSTRAINT projects_deleted_at_valid
CHECK (deleted_at IS NULL OR deleted_at >= 0);

CREATE INDEX IF NOT EXISTS ix_projects_owner_active_created
ON projects(owner_id, created_at, id)
WHERE deleted_at IS NULL;
