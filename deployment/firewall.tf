# Lightsail's PutInstancePublicPorts API (behind this resource) is authoritative:
# it CLOSES every port not present in the request. So all public ports for the
# instance must live in a single resource — multiple resources would clobber
# each other on every apply and flap the firewall.
#
# Every port_info spells out its sources (open to all, IPv4 and IPv6), though
# that's what Lightsail does when they're left out. port_info is a set, and
# provider 6.7x plans the omitted ones as unknown, so each element looked new
# and every plan replaced the resource, closing every port and reopening it
# (#241).
locals {
  public_port_sources = {
    cidrs             = ["0.0.0.0/0"]
    ipv6_cidrs        = ["::/0"]
    cidr_list_aliases = []
  }
}

resource "aws_lightsail_instance_public_ports" "vm" {
  instance_name = aws_lightsail_instance.debian_vm.name

  # SSH.
  port_info {
    protocol          = "tcp"
    from_port         = 22
    to_port           = 22
    cidrs             = local.public_port_sources.cidrs
    ipv6_cidrs        = local.public_port_sources.ipv6_cidrs
    cidr_list_aliases = local.public_port_sources.cidr_list_aliases
  }

  # Caddy: 80 for ACME HTTP-01 challenge + HTTP->HTTPS redirect, 443 for HTTPS.
  port_info {
    protocol          = "tcp"
    from_port         = 80
    to_port           = 80
    cidrs             = local.public_port_sources.cidrs
    ipv6_cidrs        = local.public_port_sources.ipv6_cidrs
    cidr_list_aliases = local.public_port_sources.cidr_list_aliases
  }
  port_info {
    protocol          = "tcp"
    from_port         = 443
    to_port           = 443
    cidrs             = local.public_port_sources.cidrs
    ipv6_cidrs        = local.public_port_sources.ipv6_cidrs
    cidr_list_aliases = local.public_port_sources.cidr_list_aliases
  }

  # LiveKit media: 7881 RTC/TCP fallback, 50000-50100 RTC/UDP. Signaling (7880)
  # is NOT exposed directly — browsers reach it as wss://<domain>/livekit through
  # Caddy on 443, which reverse-proxies to the livekit container internally.
  port_info {
    protocol          = "tcp"
    from_port         = 7881
    to_port           = 7881
    cidrs             = local.public_port_sources.cidrs
    ipv6_cidrs        = local.public_port_sources.ipv6_cidrs
    cidr_list_aliases = local.public_port_sources.cidr_list_aliases
  }
  port_info {
    protocol          = "udp"
    from_port         = 50000
    to_port           = 50100
    cidrs             = local.public_port_sources.cidrs
    ipv6_cidrs        = local.public_port_sources.ipv6_cidrs
    cidr_list_aliases = local.public_port_sources.cidr_list_aliases
  }
}
