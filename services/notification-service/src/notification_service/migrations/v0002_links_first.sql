-- Source: docs/implementation/TECHNICAL-BLUEPRINT.md section 3. A test compares the two.
CREATE INDEX notifications_links_idx ON notifications (next_attempt_at)
    WHERE status = 'PENDING' AND template IN ('verify_email','reset_password');
