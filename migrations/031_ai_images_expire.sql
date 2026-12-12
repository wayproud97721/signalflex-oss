-- Images of finished AI jobs are erased after a few hours, so an image-only owner
-- input may end up with neither text nor image.
ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_input_present;
