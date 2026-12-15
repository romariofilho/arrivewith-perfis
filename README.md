# arrivewith-perfis

Car profiles for the ArriveWith app (Android and Android Auto), served by GitHub Pages at
`https://romariofilho.github.io/arrivewith-perfis/perfis/`.

- `perfis/indice.json`: the index (`id`, `versao`, `formato`, `sha256` of each profile; expires in 30 days).
- `perfis/<id>-<versao>.json`: each profile (which OBD2 read requests give the battery level of a car model).
- One `.sig` next to each file: an **ECDSA P-256 / SHA-256** signature (DER).

The app checks every signature with the public key built into it, the expiry, the `sha256`, the
format and the version before using a profile, and only accepts read-only OBD2 requests. A file that
fails any check is ignored.

## Speed cameras by state (`radares/`)

`radares/<UF>.json.gz` (one per Brazilian state) and `radares/indice.json` are generated once a week by
`ferramentas/gerar_radares.py` from the Geofabrik extract of Brazil, by the workflow in
`.github/workflows/radares.yml`, and published straight to Pages (they are not committed). Each file
lists the speed cameras (`highway=speed_camera` with `maxspeed`) inside the state's bounding box, with
the shape of their road. The app picks the state from its position on the device and downloads only
that state's file: the position never leaves the phone.

## Charging stations by state (`carregadores/`)

`carregadores/<UF>.json.gz` and `carregadores/indice.json` come from the same generator and workflow
(`--carregadores`): the `amenity=charging_station` nodes and ways inside each state's bounding box,
with name, operator, connectors, power and address when tagged. The app downloads the files of the
states around its position (picked on the device) and searches them locally.

Speed camera and charging station data © OpenStreetMap contributors, available under the
[Open Database License (ODbL)](https://www.openstreetmap.org/copyright).

This repository holds only these public files and the generator: no app code, no user data.
