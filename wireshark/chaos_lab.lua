-- Wireshark dissector for the AI Network Chaos Lab's TCP framing.
-- Wire format: [4-byte big-endian length N][N bytes of UTF-8 JSON]   (see network/protocol.py)
-- Install: copy this file to your "Personal Lua Plugins" folder (Help > About Wireshark > Folders)
-- and restart Wireshark. Display filter: chaoslab
-- Written for the project; not run against Wireshark in the build environment (see docs/WIRESHARK_GUIDE.md).

local chaoslab = Proto("chaoslab", "Chaos Lab message")

local f_length = ProtoField.uint32("chaoslab.length", "Length", base.DEC)
local f_json   = ProtoField.string("chaoslab.json", "JSON")
chaoslab.fields = { f_length, f_json }

local HEADER = 4

local function message_length(tvb, pinfo, offset)
    return HEADER + tvb(offset, HEADER):uint()
end

local function dissect_message(tvb, pinfo, tree)
    local length = tvb(0, HEADER):uint()
    pinfo.cols.protocol = "CHAOSLAB"
    local subtree = tree:add(chaoslab, tvb(), "Chaos Lab message (" .. length .. " bytes of JSON)")
    subtree:add(f_length, tvb(0, HEADER))
    if length > 0 then
        local text = tvb(HEADER, length):string()
        subtree:add(f_json, tvb(HEADER, length), text)
        local kind = string.match(text, '"type"%s*:%s*"([%w_]+)"')
        if kind then
            pinfo.cols.info:append(" [" .. kind .. "]")
        end
    end
    return tvb:len()
end

function chaoslab.dissector(tvb, pinfo, tree)
    dissect_tcp_pdus(tvb, tree, HEADER, message_length, dissect_message)
    return tvb:len()
end

local tcp_table = DissectorTable.get("tcp.port")
for _, port in ipairs({ 9001, 9101, 9401 }) do
    tcp_table:add(port, chaoslab)
end
