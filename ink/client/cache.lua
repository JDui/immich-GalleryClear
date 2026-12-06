local ffi = require("ffi")
ffi.cdef[[int mkdir(const char *, unsigned int);]]

local Cache = {}
Cache.__index = Cache

local SLOTS, LIMIT = 6, 2 * 1024 * 1024

function Cache.new(path)
    if ffi.C.mkdir(path, 448) ~= 0 and ffi.errno() ~= 17 then
        error("Cannot create preview cache")
    end
    local self = setmetatable({directory = path, slots = {}, items = {}, sequence = 0}, Cache)
    os.remove(path .. "/preview.tmp")
    for index = 1, SLOTS do
        local name = self:filename(index)
        local file = io.open(name, "rb")
        if file then
            local data = file:read(512) or ""
            local stamp, key, position = data:match("^(%d+) ([^\n]+)\n()")
            local valid = stamp and file:seek("end") <= LIMIT + position - 1
            file:close()
            if valid then
                local item = {key = key, stamp = tonumber(stamp), offset = position - 1, index = index}
                self.slots[index] = item
                if not self.items[key] or self.items[key].stamp < item.stamp then self.items[key] = item end
                self.sequence = math.max(self.sequence, item.stamp)
            else
                os.remove(name)
            end
        end
    end
    return self
end

function Cache:filename(index)
    return string.format("%s/%d.preview", self.directory, index)
end

function Cache:get(key)
    local entry = self.items[key]
    if not entry then return nil end
    local file = io.open(self:filename(entry.index), "rb")
    if not file then return nil end
    file:seek("set", entry.offset)
    local body = file:read(LIMIT + 1)
    file:close()
    if body and #body <= LIMIT then return body end
end

function Cache:put(key, body)
    if self.items[key] then return true end
    if #body > LIMIT or #key > 400 or key:find("\n", 1, true) then return false end
    local index = 1
    for at = 1, SLOTS do
        if not self.slots[at] then index = at; break end
        if self.slots[at].stamp < self.slots[index].stamp then index = at end
    end
    local sequence = self.sequence + 1
    local header = tostring(sequence) .. " " .. key .. "\n"
    local temp = self.directory .. "/preview.tmp"
    local file = io.open(temp, "wb")
    if not file then return false end
    local written = file:write(header, body)
    local closed = file:close()
    if not written or not closed or not os.rename(temp, self:filename(index)) then
        os.remove(temp)
        return false
    end
    local old = self.slots[index]
    if old and self.items[old.key] == old then self.items[old.key] = nil end
    local entry = {key = key, stamp = sequence, offset = #header, index = index}
    self.items[key], self.slots[index], self.sequence = entry, entry, sequence
    return true
end

return {new = Cache.new, slots = SLOTS, limit = LIMIT}
