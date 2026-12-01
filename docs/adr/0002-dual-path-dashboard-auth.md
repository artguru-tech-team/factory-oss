# 0002. Origin JWT verification for tunnelled access and local key for loopback

Authenticate external dashboard traffic through Cloudflare Access and verify the Access JWT at the origin server instead of embedding a secret query key in owner links, while keeping a local `?k=` key for loopback requests. This gives owner browser sessions zero-trust login without building custom auth or leaking secrets in URLs, while letting local watchdogs and scripts call the server without tunnel service tokens.

Date: 2026-10-29
