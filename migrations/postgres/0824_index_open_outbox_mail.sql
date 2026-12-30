-- 0824_index_open_outbox_mail.sql
-- Additive only. Every 30 seconds the welcome retry pass (auth_mail_outbox_postgres.list_due_welcome_ids) asks for
-- mail that is new, due for another try, or was left mid-send. mail_outbox_pending_claim_idx leaves out mail that
-- is being sent, so no index covered the whole question and each pass read every mail ever queued. This index holds
-- only mail that can still need work, in the order the pass reads it; mail that was sent, given up on or has an
-- unknown outcome leaves it.
--
-- Records no user choice and changes no rows. Rollback: drop the index; the read is then correct again, just
-- unindexed.

create index if not exists mail_outbox_open_idx
  on app.mail_outbox ((coalesce(next_attempt_at, claimed_at, created_at)), id)
  where delivery_status in ('pending', 'sending')
     or (delivery_status = 'failed' and next_attempt_at is not null);
