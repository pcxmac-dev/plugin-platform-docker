# Licence requirements: plugin-platform-docker

What the licences of this repository, and of what it uses, ask of anyone who copies, ships or runs it.

## This repository's code

Everything in this repository that is not listed under the next heading is Liminal's own code, released under the
BSD Zero Clause License (0BSD, SPDX `0BSD`). The full text is in [LICENSE](LICENSE). In short: use it for anything,
copy it, change it, ship it or sell it, with or without credit. There are no conditions, and there is no warranty.

The copyright holder (the Liminal authors, pcxmac-dev) may release future versions under a stricter licence if that
is ever needed. Every version already released stays 0BSD: what you have under 0BSD, you keep under 0BSD.

Outside contributions are accepted only under 0BSD, on terms that keep that freedom: by sending one, you release it
under 0BSD and agree that the copyright holder may release later versions, your contribution included, under a
stricter licence.

## Third-party parts in this repository

None. The files under `tests/data/` are Liminal's own, made-up command output for the tests.

## Dependencies (installed, not included)

- **liminal-libs** (`liminal-libs>=1.116.5`): Liminal's own library (pcxmac-dev/liminal-libs). It is 0BSD under the same decision (D21) as this repository. Its own bundled parts and dependencies are listed in its LICENSE.md.
- **pytest** (the `dev` extra, for the tests only; not needed to run the plugin): MIT.

These are installed by pip beside this package. None of them is included in this repository. They are notice-only: if you redistribute one, keep its licence notice with it.

## Software and services it drives

- **Docker Engine** and the **docker CLI** (Docker, Inc.; Moby): Apache-2.0. Run as a separate program and through the Engine's API, on this machine, its contexts, a remote host or inside Liminal's WSL distributions.
- **Docker Desktop**, if that is the engine you use: the Docker Subscription Service Agreement (proprietary). Free for personal use, education, non-commercial open source and businesses with fewer than 250 employees and less than $10 million a year; a paid subscription otherwise. Docker Engine inside a WSL distribution avoids it.
- **Docker Hub** (Docker Terms of Use, linked on the plugin's page; pull and search rate limits), **Quay.io** (Red Hat; terms not linked: UNKNOWN, to check), **Artifact Hub** (a CNCF project; terms not linked: UNKNOWN, to check), and any OCI registry: searched and read through their APIs.
- The images you pull: each under its own licence. The plugin's curated picks are labelled as their makers label them: nginx and OpenResty BSD-2-Clause; Caddy, httpd and nginx-unprivileged's images Apache-2.0; Traefik, docker-mailserver, Mailu and mox MIT; HAProxy GPL-2.0; SWAG, mailcow, Maddy and iRedMail GPL-3.0; Stalwart AGPL-3.0 (core) with a proprietary enterprise licence; Poste.io proprietary freeware (the free edition is for personal use). They are suggestions: nothing is pulled until you ask, and stacks are never pulled.

Listing those picks asks nothing of Liminal. What a pick asks falls on whoever runs it: Poste.io's free edition is for personal use only, and running a modified Stalwart (AGPL-3.0) as a network service brings a duty to offer its source. Pushing or exporting an image that holds GPL software brings that software's source duties.

None of this is shipped by Liminal. You install it, or the plugin installs it on your machine when you ask, and you accept its licence or terms. Liminal runs it as a separate program or talks to it through its API; nothing of it is copied into this repository or linked into its code. So its licence puts no requirement on this repository's code. It binds whoever installs, runs or redistributes that software.

## Data terms

- Registry search answers (Docker Hub, Quay.io, Artifact Hub) are shown to you and not kept for anyone else: Docker Hub's under the Docker Terms of Use; Quay.io's and Artifact Hub's terms: to confirm.

Liminal's master licence summary: https://github.com/pcxmac-dev/liminal/blob/main/LICENSES.md
