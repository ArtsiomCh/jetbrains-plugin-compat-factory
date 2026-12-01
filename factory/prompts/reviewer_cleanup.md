This run also removes $kinds API usages. A usage left in place is fine when the
coder's reason for it holds up against the code and the platform sources. Removing them is optional
cleanup: when a concern comes from what the replacement of one of these usages itself changes (the
code runs again or is cancelled differently, results arrive outside the lock they had, defaults some
color schemes had are gone) and no small change restores that, ask in the concern to revert that call
site and leave the usage with a reason; don't propose a new mechanism. Never ask to revert a fix for a
blocking problem. A usage marked as reported on the oldest verified IDE too isn't new on the target:
replacing it is fine only if nothing callers or users rely on changes.
