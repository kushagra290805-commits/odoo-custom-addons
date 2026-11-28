# Visual review canary (not a rollout)

Disabled by default and intended for a disposable workspace only. The stock React build adapter packages exact Vite output, checks it in local Chrome, and saves the bytes with a pending review intent. No Supervisor is contacted. Earlier independent generation preview acceptance still applies. This is not a deployable replacement for general project builds. Custom Vite configurations and unsupported output are rejected. The test fixture module is for a disposable canary only.
