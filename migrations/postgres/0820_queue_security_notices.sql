-- 0820_queue_security_notices.sql
-- Additive only. An account's security emails (a sign-in from a new device, a changed password, changed
-- administrator permissions) wait in the mail outbox like the welcome email, and the same worker sends them.
-- notice_kind names the event; notice_detail holds the one word group the text needs, a device or a username.
-- Neither ever holds a code, a link or an address.
--
-- Records no user choice and changes no rows. Rollback: delete the 'security_notice' rows, restore the earlier
-- category check and drop both columns.

alter table app.mail_outbox
  add column if not exists notice_kind text,
  add column if not exists notice_detail text;

alter table app.mail_outbox
  drop constraint if exists mail_outbox_message_category_check;

alter table app.mail_outbox
  add constraint mail_outbox_message_category_check
  check (message_category in ('welcome', 'password_reset', 'account_invitation', 'security_notice'));

alter table app.mail_outbox
  drop constraint if exists mail_outbox_notice_check;

alter table app.mail_outbox
  add constraint mail_outbox_notice_check
  check ((message_category = 'security_notice') = (notice_kind is not null and notice_detail is not null));
