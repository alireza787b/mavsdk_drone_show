# Sign in and recover your password

Sign in with **admin** and the password you chose during GCS installation. A
repaired or restored station keeps its existing accounts.

## Sign out on a shared computer

Open your profile at the bottom of the MDS sidebar and choose **Log out**.
Wait for the **Sign in** screen before handing over the computer. Sign out
separately on each browser where you signed in.

![MDS Overview with the operator profile open and Log out in the lower-right corner](../assets/operator-overview/mds-sign-out.png)

## Forgot your password?

SSH into the GCS server. In its installed MDS directory, run:

```bash
sudo ./venv/bin/python tools/mds_auth_admin.py set-password admin
```

Type the new password at the hidden prompt, then sign in again. Replace `admin`
with your account name if you use a different username. The command changes
that account's password without replacing the other accounts.

If you can still sign in, open your sidebar profile to change your password.
An administrator can manage other accounts under **Security**.

## Administration

For roles, machine API tokens, unattended setup and network controls, use the
[GCS authentication reference](gcs-auth-reference.md). Browser sign-in and
companion machine credentials have separate purposes.

Previous: [Install a ground station](gcs-setup.md) · Next: [Documentation](../README.md)

<a id="security-modes"></a>

<a id="source-of-truth"></a>

<a id="bootstrap"></a>

<a id="dashboard-ui"></a>

<a id="ssh-recovery-cli"></a>

<a id="api-and-swagger-docs"></a>

<a id="drone-and-sitl-impact"></a>

<a id="current-drones"></a>

<a id="new-drone-bootstrap"></a>

<a id="sitl-containers"></a>

<a id="enabling-or-disabling-api-auth"></a>

<a id="network-restriction"></a>

<a id="operational-checklist"></a>

[Detailed authentication and security procedures](gcs-auth-reference.md).
