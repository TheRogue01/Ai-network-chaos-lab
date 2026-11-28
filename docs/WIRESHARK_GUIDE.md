# Seeing the lab's packets in Wireshark (free)

The lab's traffic is real TCP and UDP on your own computer (127.0.0.1, "loopback"). Wireshark
can capture it, so you can show the protocol at the byte level: the TCP three-way handshake, the
4-byte length prefix in front of every TCP message, and the sequence numbers inside every UDP
datagram. This is the best proof in a presentation that the lab sends real network traffic and
does not just simulate it.

Everything here is free. Wireshark is open source.

## 1. Install (Windows, about 5 minutes)

1. Download Wireshark from <https://www.wireshark.org/download.html> (Windows x64 Installer).
2. Run the installer. When it offers **Npcap**, keep it ticked. On the Npcap screen tick
   **"Support loopback traffic ("Npcap Loopback Adapter" will be created)"**. Without it Windows
   cannot capture traffic to 127.0.0.1.
3. Restart the computer if the installer asks you to.

If you installed Wireshark earlier without loopback support, run the Npcap installer again
(<https://npcap.com>) and tick the loopback option.

## 2. Start a capture

1. Start the lab (`streamlit run app.py`) and press **Start all devices** if it is not running.
2. Open Wireshark. In the list of interfaces, double-click **"Adapter for loopback traffic capture"**
   (older versions call it **"Npcap Loopback Adapter"**).
3. Type a display filter in the bar at the top and press Enter:

| What you want to see | Display filter |
|---|---|
| Everything the lab sends | `tcp.port in {9001 9101 9401} or udp.port in {9002 9102}` |
| TCP only, client side and server side | `tcp.port == 9101 or tcp.port == 9001` |
| UDP only | `udp.port == 9102 or udp.port == 9002` |
| Only the multi-hop router (router-1) | `tcp.port == 9401` |

The lab's ports, with the default devices:

| Port | What listens there |
|---|---|
| 9001 | tcp-server-1 itself |
| 9101 | the link (chaos proxy) in front of tcp-server-1: the clients connect here |
| 9002 | udp-server-1 itself |
| 9102 | the link (chaos proxy) in front of udp-server-1 |
| 9401 | router-1 (after "Add multi-hop demo"): forwards to 9101, which forwards to 9001 |

So each message appears **twice** (or three times through the router): once from the client to
the link, and again from the link to the server. That double appearance is the chaos proxy
working.

## 3. Things to show

### a) The TCP three-way handshake

On the Network Topology page, stop and start `tcp-client-1` (or press Start all devices). With the
TCP filter you see

    SYN        client -> 9101
    SYN, ACK   9101   -> client
    ACK        client -> 9101

and right after it the same three packets between the proxy and port 9001: the proxy opens its
own connection to the server for every client. Ending a connection shows `FIN, ACK` from each side.

### b) The 4-byte length prefix (our framing protocol)

TCP is a byte stream without message boundaries, so the lab puts a 4-byte big-endian length in
front of every JSON message (`network/protocol.py`). To see it:

1. Send a message on the TCP/UDP Traffic page ("Send a message").
2. Right-click a TCP packet with data on port 9101 → **Follow → TCP Stream**.
3. Switch "Show data as" to **Hex Dump**. Every message starts with 4 bytes such as
   `00 00 00 3b` (= 59), followed by exactly 59 bytes of JSON like
   `{"type": "message", "seq": 3, "text": "hello"}`. The reply has its own prefix.

The server reads exactly 4 bytes, then exactly that many bytes (`recv_exact`). That is how it
knows where one message ends when TCP delivers several in one segment or one in several.

### c) UDP sequence numbers and simulated drops

1. On the Chaos Experiments page set **Simulated UDP message drop** on `udp-server-1` to 30%.
2. Send 20 UDP messages from `udp-client-1`.
3. Filter `udp.port == 9102` and count the datagrams with `"type": "data"` (the client sends all
   20 to the link). Then filter `udp.port == 9002`: fewer data datagrams arrive at the server.
   The missing `seq` numbers are the ones the proxy dropped on purpose.
4. Statistics → Conversations → UDP shows the packet counts side by side.

This is exactly what the lab calls **application-level** loss: the datagrams leave the client and
the lab's own proxy throws some away. Nothing is lost by the network card. Say it that way in
your report.

### d) Added latency on the timeline

Set 300 ms of latency on the link of `tcp-server-1`, send a message, and add a column:
View → Time Display Format → **Seconds Since Previous Displayed Packet**. The packet from the
client reaches port 9101 immediately; the copy on port 9001 leaves the proxy about 300 ms later.
That gap is the injected delay.

### e) Retransmissions: what you will NOT see (and why)

The filter `tcp.analysis.retransmission` will normally show **nothing**. Loopback traffic is not
lost, so the operating system never has to retransmit. The lab's "latency" and "rate limit"
happen inside the proxy (it waits before forwarding), and the UDP "drops" are datagrams the proxy
chooses not to forward, so neither causes TCP retransmissions. The lab never claims to measure
TCP retransmissions, and you should not claim it either. Showing this empty result is itself a
good, honest point for the presentation.

## 4. Optional: a dissector for the lab's TCP messages

`wireshark/chaos_lab.lua` teaches Wireshark the lab's framing, so each TCP message shows up as
"Chaos Lab message" with its length and JSON text, even when TCP splits or joins messages.

1. Find your personal plugin folder: Help → About Wireshark → **Folders** → "Personal Lua Plugins"
   (on Windows usually `%APPDATA%\Wireshark\plugins`). Create the folder if it does not exist.
2. Copy `wireshark/chaos_lab.lua` there and restart Wireshark (or Analyze → Reload Lua Plugins).
3. Filter with `chaoslab`, or for example `chaoslab.json contains "ping"`.

The dissector is a small, standard Lua script (it uses Wireshark's `dissect_tcp_pdus` helper for
length-prefixed messages). It was written for this project but could not be run against Wireshark
in the build environment, so if Wireshark reports an error, the capture itself still works without
it: follow section 3b instead.

## 5. Saving evidence for the report

File → Save As → `screenshots/handshake.pcapng` (or any name). A screenshot of the Follow TCP
Stream hex view and of the UDP conversation counts makes a strong figure for the "Implementation"
or "Results" part of the report.
