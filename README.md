# arrivewith-perfis

Car profiles for the ArriveWith app (Android and Android Auto), served by GitHub Pages at
`https://romariofilho.github.io/arrivewith-perfis/perfis/`.

- `perfis/indice.json`: the index (`id`, `versao`, `formato`, `sha256` of each profile; expires in 30 days).
- `perfis/<id>-<versao>.json`: each profile (which OBD2 read requests give the battery level of a car model).
- One `.sig` next to each file: an **ECDSA P-256 / SHA-256** signature (DER).

The app checks every signature with the public key built into it, the expiry, the `sha256`, the
format and the version before using a profile, and only accepts read-only OBD2 requests. A file that
fails any check is ignored.

This repository holds only these public files: no app code, no user data.
