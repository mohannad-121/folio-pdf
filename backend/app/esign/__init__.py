"""E-signature agreements (Acrobat Sign style): the service layer behind ``app.tools.esign``.

* :mod:`.core` - settings, owners, tokens and secrets, the tamper-evident audit chain, rate limits.
* :mod:`.pdf` - page rendering, field flattening, the audit report PDF, the certificate seal.
* :mod:`.flow` - sending, routing stages, completion, emails, reminders and expiry.
* :mod:`.sender`, :mod:`.recipient`, :mod:`.manage` - the HTTP routes (mounted by ``app.tools.esign``).
"""
