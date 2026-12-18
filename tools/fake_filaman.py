"""Fake-FilaMan-Waage für lokale Tests ohne Hardware.

Bildet das WebSocket-Verhalten von FilaMan 2.0.10 nach und schreibt – wie die echte Firmware –
nfc_id und Gewicht per HTTP nach Spoolman.

    python tools/fake_filaman.py --port 8765 --spoolman http://127.0.0.1:7912

Steuerung über eine zusätzliche WebSocket-Nachricht (z. B. mit `python -m websockets ws://127.0.0.1:8765/ws`):
    {"type": "_sim", "action": "read", "sm_id": "12", "weight": 1180}   Spule auflegen (Tag lesen + einmal measure)
    {"type": "_sim", "action": "remove"}                                  Spule abnehmen
    {"type": "_sim", "action": "empty"}                                   leeren Tag auflegen
    {"type": "_sim", "action": "unknown"}                                 Tag ohne Spoolman-ID auflegen

oder bequemer per Kommandozeile (z. B. für die Inventur):
    python tools/fake_filaman.py sim read 12 --weight 1180
    python tools/fake_filaman.py sim read 12            # nur Tag, keine Messung (→ "nochmal auflegen")
    python tools/fake_filaman.py sim empty | unknown | remove

Wie die Firmware schickt der Fake pro Auflegen genau EINMAL PUT /spool/{id}/measure (Brutto), sobald das
Gewicht "stabil" ist (> 5 g, nach --measure-delay Sekunden). Und wie die Firmware meldet er den gelesenen Tag
erst --nfc-delay Sekunden nach dem Lesen per WebSocket (scanRfidTask: vTaskDelay(3000) vor sendNfcData) –
die Messung landet in Spoolman also meist VOR der Tag-Meldung.
"""

import argparse
import asyncio
import json
import random

import httpx
from websockets.asyncio.server import serve

clients = set()
state = {"weight": 0}


async def broadcast(data):
    text = json.dumps(data)
    for ws in list(clients):
        try:
            await ws.send(text)
        except Exception:  # noqa: BLE001
            pass


async def write(args, payload):
    await broadcast({"type": "nfcData", "payload": {"info": "Schreibe Tag..."}})
    await asyncio.sleep(args.tag_delay)
    uid = ":".join(format(random.randint(0, 255), "x") for _ in range(7))
    await broadcast({"type": "nfcData", "payload": {"info": "Tag erfolgreich geschrieben"}})
    async with httpx.AsyncClient(timeout=10) as http:
        if not args.drop_nfc:
            await http.patch(f"{args.spoolman}/api/v1/spool/{payload['sm_id']}", json={"extra": {"nfc_id": json.dumps(uid)}})
        if state["weight"] > 20:
            await http.put(f"{args.spoolman}/api/v1/spool/{payload['sm_id']}/measure", json={"weight": state["weight"]})
    await asyncio.sleep(1.0)  # "Tag entfernen"
    await broadcast({"type": "writeNfcTag", "success": 1})
    await broadcast({"type": "nfcData", "payload": {}})


async def simulate(args, msg):
    action = msg.get("action")
    if action == "read":
        state["weight"] = float(msg.get("weight", 0))
        await broadcast({"type": "nfcTag", "payload": {"found": 1}})

        async def nfc_data():
            await asyncio.sleep(args.nfc_delay)
            await broadcast({"type": "nfcData", "payload": {"sm_id": str(msg["sm_id"]), "color_hex": "FFFFFF",
                                                            "type": "PLA", "brand": "Bambu Lab"}})

        async def weigh():
            await asyncio.sleep(args.measure_delay)
            async with httpx.AsyncClient(timeout=10) as http:
                await http.put(f"{args.spoolman}/api/v1/spool/{msg['sm_id']}/measure", json={"weight": state["weight"]})

        tasks = [nfc_data()] + ([weigh()] if state["weight"] > 5 else [])
        await asyncio.gather(*tasks)
    elif action == "remove":
        state["weight"] = 0
        await broadcast({"type": "nfcTag", "payload": {"found": 0}})
        await broadcast({"type": "nfcData", "payload": {}})
    elif action == "empty":
        await broadcast({"type": "nfcTag", "payload": {"found": 1}})
        await broadcast({"type": "nfcData", "payload": {"error": "Empty Tag or Data not readable"}})
    elif action == "unknown":
        await broadcast({"type": "nfcTag", "payload": {"found": 1}})
        await broadcast({"type": "nfcData", "payload": {"sm_id": "0", "color_hex": "FFFFFF", "type": "PLA"}})


async def send_sim(port: int, message: dict) -> None:
    from websockets.asyncio.client import connect

    async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
        await ws.send(json.dumps({"type": "_sim", **message}))
        await asyncio.sleep(0.3)


def main():
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "sim":
        sim = argparse.ArgumentParser(prog="fake_filaman.py sim")
        sim.add_argument("action", choices=["read", "remove", "empty", "unknown"])
        sim.add_argument("sm_id", nargs="?")
        sim.add_argument("--weight", type=float, default=0)
        sim.add_argument("--port", type=int, default=8765)
        sa = sim.parse_args(sys.argv[2:])
        msg = {"action": sa.action}
        if sa.action == "read":
            if not sa.sm_id:
                sim.error("read braucht eine Spoolman-ID")
            msg.update({"sm_id": sa.sm_id, "weight": sa.weight})
        asyncio.run(send_sim(sa.port, msg))
        return

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--spoolman", default="http://127.0.0.1:7912")
    parser.add_argument("--tag-delay", type=float, default=2.0)
    parser.add_argument("--measure-delay", type=float, default=0.5)
    parser.add_argument("--nfc-delay", type=float, default=3.0)
    parser.add_argument("--drop-nfc", action="store_true",
                        help="meldet 'geschrieben', schickt die nfc_id aber nicht an Spoolman (hängende FilaMan-API)")
    args = parser.parse_args()

    async def handler(ws):
        clients.add(ws)
        await broadcast({"type": "writeNfcTag", "success": 1})  # Verbindungs-Artefakt der Firmware
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "heartbeat":
                    await ws.send(json.dumps({"type": "heartbeat", "freeHeap": 112, "bambu_connected": 0,
                                              "spoolman_connected": 1}))
                elif msg.get("type") == "scale":
                    ok = msg.get("payload") == "tare"
                    if ok:
                        print("Tara")
                        state["weight"] = 0
                    await broadcast({"type": "scale", "payload": "success" if ok else "error"})
                elif msg.get("type") == "writeNfcTag":
                    asyncio.create_task(write(args, msg["payload"]))
                elif msg.get("type") == "_sim":
                    asyncio.create_task(simulate(args, msg))
        except Exception:  # noqa: BLE001
            pass
        finally:
            clients.discard(ws)

    async def run():
        async with serve(handler, "127.0.0.1", args.port):
            print(f"Fake-FilaMan auf ws://127.0.0.1:{args.port}/ws")
            await asyncio.Future()

    asyncio.run(run())


if __name__ == "__main__":
    main()
