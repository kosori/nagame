# 0001: Cloudflare Tunnel + Access exposure, including media

Day-1 production exposure is a single Cloudflare Tunnel + Access profile (media included) terminating at Caddy, with no direct public origin; the free-tier Tunnel terms restrict serving significant video/large-file traffic through public hostnames, a risk consciously accepted for this personal deployment. Revisit trigger: video/public weight grows, Cloudflare warns or terminates the tunnel, or terms change — exposure must stay swappable behind Caddy.

Considered and rejected: direct public VPS origin (no outer gate) and a separate unauthenticated media origin (splits the trust model and leaks Items the app never approved).
