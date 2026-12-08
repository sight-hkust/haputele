#!/bin/sh
# Phase 0 spike (#212): from Caddy's container, the Ory admin APIs must be
# unreachable by every name and address; from ory_admin they must answer.
# Then rerun ory/smoke.py through Caddy (see ../subpath/compose.yml): it
# passes only if Kratos and Hydra reach each other's admin APIs.
set -u
P=${COMPOSE_PROJECT:-haputele-spike}
fail=0

probe() { # container url expect(ok|refused)
  if docker exec "$P-$1-1" wget -q -T 3 -O /dev/null "$2" 2>/dev/null; then got=ok; else got=refused; fi
  if [ "$got" = "$3" ]; then echo "PASS  $1 -> $2: $got"; else echo "FAIL  $1 -> $2: $got, expected $3"; fail=1; fi
}

probe caddy http://kratos:4433/health/ready ok            # public port, for comparison
probe caddy http://hydra:4444/health/ready ok
probe caddy http://kratos:4434/health/ready refused       # admin, by service name
probe caddy http://hydra:4445/health/ready refused
probe caddy http://kratos-admin:4434/health/ready refused # admin alias: not on Caddy's network
probe caddy http://hydra-admin:4445/health/ready refused
probe caddy http://172.30.250.10:4434/health/ready refused # admin address: no route
probe caddy http://172.30.250.11:4445/health/ready refused
probe kratos-admin-relay http://kratos-admin:4434/health/ready ok  # from ory_admin
probe kratos-admin-relay http://hydra-admin:4445/health/ready ok

[ "$fail" = 0 ] && echo "ALL CHECKS PASSED" || echo "SOME CHECKS FAILED"
exit "$fail"
