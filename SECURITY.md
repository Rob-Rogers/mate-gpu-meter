# Security

Report security issues to Rob Rogers <rob@ontariohighspeed.ca>
instead of opening a public issue.  The applet runs unprivileged,
reads only sysfs/proc, dlopens libnvidia-ml.so.1 when present, and
never shells out or uses the network.

No warranty: see README and LICENSE.
