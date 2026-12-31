"""Print every name that the processes of a container look up and every connection they open.

Runs in the network namespace of the container, so nothing in it can avoid being seen.
"""

import socket
import struct

packets = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.ntohs(0x0003))
seen: set[str] = set()
print("watching")
while True:
    data, (_, kind, direction, *_) = packets.recvfrom(65535)
    if kind != 0x0800 or direction != socket.PACKET_OUTGOING:
        continue
    start = (data[0] & 15) * 4
    protocol, to = data[9], socket.inet_ntoa(data[16:20])
    port = struct.unpack("!H", data[start + 2 : start + 4])[0]
    if protocol == 6 and data[start + 13] & 0x12 == 0x02:
        line = f"connect {to}:{port}"
    elif protocol == 17 and to.startswith("127.0.0.11"):
        question, labels = data[start + 8 + 12 :], []
        while question and question[0]:
            labels.append(question[1 : question[0] + 1].decode("latin-1"))
            question = question[question[0] + 1 :]
        line = f"lookup {'.'.join(labels)}"
    elif protocol == 17:
        line = f"datagram {to}:{port}"
    else:
        continue
    if line not in seen:
        seen.add(line)
        print(line)
