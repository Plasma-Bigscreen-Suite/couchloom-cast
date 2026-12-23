# Network: what Couchloom Cast needs

Everything stays inside the home: no STUN or TURN server, no cloud relay, no port open to the
internet. This page is for a phone and a TV on separate networks (VLANs) with a router between
them, and for a TV with a firewall. On one plain home network there is normally nothing to do.

The facts are from the receiver's code and from aiortc 1.18.0 and aioice 0.15.1, the versions in
the lock. What still has to be tried on a real routed VLAN is in [DEVICE-TESTS.md](DEVICE-TESTS.md).

## Ports

| What | Port on the TV | Who starts it | Across a router |
|---|---|---|---|
| Phones: pairing, casts, remote, file transfers, mirroring's signalling | TCP 8771 (TLS, IPv4, every interface) | the phone | yes, with a rule |
| Mirroring's picture and sound | UDP, one port per TV address, for each mirror: any the system picks (Linux's default range: 32768-60999), or one of [your own range](#a-smaller-udp-range) | both ends, at the same time | yes, with a rule |
| AirPlay from an iPhone, while it is on | TCP and UDP 7100-7102 | the phone | no: iPhones find it by mDNS only ([DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md#airplay)) |
| Finding the TV (mDNS, `_couchloom-cast._tcp`) | UDP 5353, multicast 224.0.0.251 | both ends | no: multicast stays on one network |
| Browser access (Safari, guests) | TCP 8772 on 127.0.0.1 only, behind your own reverse proxy | the proxy | the proxy's port, not 8772 |
| The same, for a reverse proxy on another computer; off unless its address is set on the TV | TCP 8773 (TLS) on the home network | the proxy | from the proxy only |

8771 and 8772 are the defaults of `native_port` and `browser_port` in `receiver.json`.

### A smaller UDP range

A firewall is easier to set up for twenty ports than for thirty thousand. Write
`media/mirror.json` in the settings folder (`~/.config/couchloom-cast/`, in the Flatpak
`~/.var/app/io.github.plasmabigscreensuite.CouchloomCast/config/couchloom-cast/`):

```json
{"ports": "47800-47819"}
```

and restart the receiver, which reads it only when it starts: `systemctl --user restart couchloom-castd`.
Both numbers are between 1024 and 65535. A mirror takes one port on each of the TV's addresses and gives
it back at the end; twenty are plenty. A file with a mistake in it is ignored and any port is used again:
the doctor and the receiver's log say so. When no port of the range is free, mirroring fails with "The TV
has no home network address to mirror over", and the log has `No free port in 47800-47819`.

## How a mirror connects

1. The phone sends its offer and its addresses over the connection it already has on TCP 8771.
2. The TV opens a UDP port on each of its home-network addresses and answers with them.
3. Both ends send small UDP checks to each other's addresses. The first pair that works both ways is
   used; the picture and the sound are then encrypted (DTLS, then SRTP) over that same pair of ports.
4. If no pair works within 20 seconds, the TV gives up and tells the phone why.

What follows from this:

- **The direction that matters is phone to TV.** When the phone's checks arrive, the TV learns the
  phone's address from them, and its answers go back along the same connection. A router that
  remembers connections (nearly all do) needs no rule from the TV to the phone.
- **Phones may hide their address behind a `.local` name.** Such a name cannot be looked up across a
  router; the TV waits one second for it and goes on. Mirroring still connects if the phone's checks
  reach the TV.
- **Only home addresses are used, on both ends**: 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16,
  169.254.0.0/16, IPv6 ULA (`fc00::/7`) and IPv6 link-local. The TV never offers a public address, and a
  check that comes from one is dropped unanswered (the log counts them: `check(s) from outside the home
  network ignored`). If your phones have public IPv6 addresses, they must also have a private one.
- **A TV with several home addresses offers them all**, except those of Docker, virtual machines and VPNs
  (known by the interface's name), which are offered only when there is no other.
- **Sound needs nothing more of the network**: it travels with the picture, on the same ports.
- **IPv6 is enough for the picture but not for the rest**: port 8771 is IPv4 only.
- **Packet size.** The TV's encrypted packets are at most 1200 bytes, so a path that carries 1280 bytes
  (IPv6's minimum) does not split them.

## A phone and a TV on separate VLANs

1. Give the TV a fixed address (a DHCP reservation), so the rules and the phone's setting keep working.
2. Let the phone's network reach the TV with the two rules below. A
   [smaller UDP range](#a-smaller-udp-range) makes the second one much tighter.
3. Pair by address. The phone cannot find the TV by itself across a router, and without a browser
   address the QR code names a `.local` host that does not resolve there either: on the phone choose
   **Enter address**, type the TV's IPv4 address, then the code the TV shows.

### The rules

Only from the phones' network (or better, from the phones' reserved addresses), only to the TV:

| From | To | Protocol and port | For |
|---|---|---|---|
| phones | the TV's address | TCP 8771 | everything but the picture |
| phones | the TV's address | UDP 32768-60999, or your own range | mirroring only; leave it out if you do not mirror |
| the TV | phones | answers to the above (established connections) | |

Not needed: any rule from or to the internet, a rule for new connections from the TV to the phones,
multicast between the networks, TCP 8772. Do not open "everything" between the two networks to make
mirroring work: if these two rules are not enough, something else is wrong.

The UDP rule also lets those phones reach any other program on the TV that listens on a UDP port in
that range, which is why it should name the phones, and the ports, as narrowly as you can.

In these examples the phones are on 192.168.10.0/24, the TV is 192.168.20.5 and `media/mirror.json` has
47800-47819; put in your own, or 32768-60999 without that file. On
a router with nftables, `lan_phones` and `lan_tv` are its interfaces, in a chain that drops the rest:

```
ct state established,related accept
iifname "lan_phones" oifname "lan_tv" ip saddr 192.168.10.0/24 ip daddr 192.168.20.5 tcp dport 8771 accept
iifname "lan_phones" oifname "lan_tv" ip saddr 192.168.10.0/24 ip daddr 192.168.20.5 udp dport 47800-47819 accept
```

If the TV has a firewall of its own, it needs the same two. ufw:

```sh
sudo ufw allow from 192.168.10.0/24 to any port 8771 proto tcp
sudo ufw allow from 192.168.10.0/24 to any port 47800:47819 proto udp
```

firewalld (in the zone of the TV's interface):

```sh
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.10.0/24 port port=8771 protocol=tcp accept'
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.10.0/24 port port=47800-47819 protocol=udp accept'
sudo firewall-cmd --reload
```

The doctor prints the range in use; the system's own is in `/proc/sys/net/ipv4/ip_local_port_range`.

A Wi-Fi network with client isolation (most guest networks) keeps the phone from every other device;
no rule on the TV changes that.

## Check it

The doctor prints the TV's addresses, whether a firewall is on and the ports it needs
([DIAGNOSTICS.md](../packaging/docs/DIAGNOSTICS.md)). With the phone's address it also looks at the way
to that phone; open Couchloom Cast on the phone first:

```sh
couchloom-cast-doctor --peer 192.168.10.23
```

It can tell whether the phone is on another network, whether it is connected on TCP 8771 at that moment
(which proves that rule), and whether it answers a ping. It **cannot** tell whether the phone's UDP
reaches the TV: only a mirror shows that. Start one and look for `ICE completed` in the receiver's log
([TROUBLESHOOTING.md](TROUBLESHOOTING.md)).
