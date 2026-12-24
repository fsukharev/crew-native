# Access and infrastructure checks

Define the operation and authorized boundary. Inspect versions and configuration first, then relevant logs. Never expose credentials.

Test the target operation as the intended user with the intended client and network route. An open port shows connectivity. A key file shows existence. Specify what you tested locally, on the server and on external devices.

Distinguish missing credentials, expiry, insufficient rights and the wrong environment. Use approved stores only. On 401 or 403 find the access owner before creating credentials.

Prepare alternate access and rollback before changing SSH, networks or firewalls. Revocation, policy changes and production changes require explicit permission. Verify the end goal afterward.

Record only the store location or variable name, access procedure and verification date in memory. Exclude passwords and key values.
