-- Restricted-channel analysis posts can carry a picture:
-- * the original image, only when the owner's own collector account owns the channel
--   (creator, or an admin who can post there), checked by the watcher on every read;
-- * otherwise a reconstructed level chart drawn from the extracted prices.
ALTER TABLE sources ADD COLUMN ai_own_channel boolean;
ALTER TABLE ai_jobs ADD COLUMN own_channel boolean NOT NULL DEFAULT false;
ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_output_kind_check;
ALTER TABLE ai_jobs ADD CONSTRAINT ai_jobs_output_kind_check CHECK (output_kind IN
    ('text','original_image','reconstructed_chart','analysis','analysis_image','analysis_chart'));
