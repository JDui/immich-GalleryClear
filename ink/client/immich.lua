local http = require("socket.http")
local socket = require("socket")
local ltn12 = require("ltn12")
local json = require("dkjson")

local Immich = {}
Immich.__index = Immich

local function uuid(value)
    return type(value) == "string" and #value == 36
        and value:match("^%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x+$") ~= nil
end

local function read_config(path)
    local config = {
        filter_mode = "exclude-prescreen", seen_album = "immichClearSeen",
        collection_album = "iCCollection", page_size = 24, undo_history = 20,
        connect_timeout_sec = 5, request_timeout_sec = 15, pagepress_debounce_ms = 250,
    }
    local file = assert(io.open(path, "r"), "Missing config.conf")
    local section
    for line in file:lines() do
        line = line:match("^%s*(.-)%s*$")
        local heading = line:match("^%[([%w_-]+)%]$")
        if heading then
            section = heading
        elseif section == "immich" or section == "gallery" or section == "interaction" then
            local key, value = line:match("^([%w_]+)%s*=%s*(.-)%s*$")
            if key then config[key] = value end
        end
    end
    file:close()
    config.base_url = (config.base_url or ""):gsub("/+$", ""):gsub("/api$", "")
    assert(#config.base_url <= 240 and config.base_url:match("^http://[%w%.%-:%[%]]+[/a-zA-Z0-9_.%-]*$"),
        "Set base_url to a LAN http:// address in config.conf")
    assert((config.api_key or ""):match("^[%w_%-]+$"), "Missing or invalid api_key")
    assert(config.filter_mode == "all" or config.filter_mode == "exclude-prescreen"
        or config.filter_mode == "exclude-albums", "Unknown filter_mode")
    assert(config.seen_album ~= config.collection_album, "Tracking album names must differ")
    config.page_size = math.max(1, math.min(250, math.floor(tonumber(config.page_size) or 24)))
    config.undo_history = math.max(1, math.min(50, math.floor(tonumber(config.undo_history) or 20)))
    config.connect_timeout_sec = math.max(1, math.min(20, tonumber(config.connect_timeout_sec) or 5))
    config.request_timeout_sec = math.max(1, math.min(30, tonumber(config.request_timeout_sec) or 15))
    config.pagepress_debounce_ms = math.max(0, math.min(1000, tonumber(config.pagepress_debounce_ms) or 250))
    return config
end

local function request_socket(config)
    local connection = assert(socket.tcp())
    local call = {socket = connection}
    function call:connect(host, port)
        connection:settimeout(config.connect_timeout_sec, "t")
        local ok, err = connection:connect(host, port)
        connection:settimeout(config.request_timeout_sec, "t")
        return ok, err
    end
    for _, method in ipairs({"send", "receive", "close", "settimeout", "getfd", "dirty"}) do
        call[method] = function(_, ...)
            return connection[method](connection, ...)
        end
    end
    return call
end

function Immich.new(config)
    return setmetatable({config = config}, Immich)
end

function Immich:request(method, path, value, binary)
    local chunks, size = {}, 0
    local headers = {["x-api-key"] = self.config.api_key, accept = binary and "image/*" or "application/json"}
    local request = {
        url = self.config.base_url .. "/api" .. path, method = method, headers = headers,
        redirect = false, create = function() return request_socket(self.config) end,
        sink = function(chunk)
            if chunk then
                size = size + #chunk
                if size > 8 * 1024 * 1024 then return nil, "Response exceeds 8 MiB" end
                chunks[#chunks + 1] = chunk
            end
            return 1
        end,
    }
    if value then
        local body = json.encode(value)
        headers["content-type"] = "application/json"
        headers["content-length"] = #body
        request.source = ltn12.source.string(body)
    end
    local ok, status = http.request(request)
    if not ok then error("Immich connection failed: " .. tostring(status), 0) end
    return table.concat(chunks), status
end

function Immich:api(method, path, value)
    local body, status = self:request(method, path, value)
    if status < 200 or status >= 300 then error("Immich HTTP " .. status .. " " .. method .. " " .. path, 0) end
    if body == "" then return {} end
    local value, _, err = json.decode(body, 1, nil)
    if type(value) ~= "table" then error("Invalid Immich JSON: " .. tostring(err), 0) end
    return value
end

function Immich:account()
    local user = self:api("GET", "/users/me")
    assert(uuid(user.id), "Immich user identity unavailable")
    local stats = self:api("GET", "/assets/statistics")
    local pages = stats.images and math.max(1, math.ceil(stats.images / self.config.page_size))
    return {owner = user.id, pages = pages}
end

function Immich:album_counts()
    local albums = self:api("GET", "/albums")
    local function count(name)
        for _, album in ipairs(albums) do
            if album.albumName == name and uuid(album.id) then
                return tonumber(album.assetCount)
            end
        end
        return 0
    end
    return {seen = count(self.config.seen_album), favorites = count(self.config.collection_album)}
end

function Immich:membership(id)
    assert(uuid(id), "Invalid asset ID")
    local matches = {}
    for _, album in ipairs(self:api("GET", "/albums?assetId=" .. id)) do
        if uuid(album.id) then matches[album.id] = album.albumName end
    end
    return matches
end

function Immich:excluded(id)
    if self.config.filter_mode == "all" then return false end
    for _, name in pairs(self:membership(id)) do
        if self.config.filter_mode == "exclude-albums"
            or name == self.config.seen_album or name == self.config.collection_album then
            return true
        end
    end
    return false
end

function Immich:choose(account, ignored, avoid_page)
    local tried = {}
    local pages = account.pages
    if not pages then error("Immich did not return an image count", 0) end
    local skip = pages > 1 and avoid_page and avoid_page >= 1 and avoid_page <= pages and avoid_page
    local available = skip and pages - 1 or pages
    local fallback
    for _ = 1, math.min(8, available) do
        local page = math.random(available)
        if skip and page >= skip then page = page + 1 end
        while tried[page] do
            page = page % pages + 1
            if page == skip then page = page % pages + 1 end
        end
        tried[page] = true
        local assets = self:api("POST", "/search/metadata", {
            type = "IMAGE", page = page, size = self.config.page_size, isTrashed = false,
        }).assets
        assert(assets and type(assets.items) == "table", "Missing Immich asset list")
        local items = assets.items
        for at = #items, 1, -1 do
            local other = math.random(at)
            items[at], items[other] = items[other], items[at]
            local asset = items[at]
            if uuid(asset.id) and not ignored[asset.id] and asset.type == "IMAGE"
                and not asset.isTrashed and not asset.isOffline then
                local choice = {id = asset.id, page = page}
                if not self:excluded(asset.id) then return choice end
                if not fallback then fallback = choice end
            end
        end
    end
    if self.config.allow_seen_fallback == "true" and fallback then return fallback end
    error("No eligible image found in sampled pages", 0)
end

function Immich:preview(id)
    assert(uuid(id), "Invalid preview asset ID")
    for _, size in ipairs({"preview", "thumbnail"}) do
        local body, status = self:request("GET", "/assets/" .. id .. "/thumbnail?size=" .. size, nil, true)
        if status == 200 and #body > 12 then return body end
    end
    error("Preview is unavailable", 0)
end

function Immich:album_id(name, albums)
    for _, album in ipairs(albums) do
        if album.albumName == name and uuid(album.id) then return album.id end
    end
    local result = self:api("POST", "/albums", {albumName = name, assetIds = {}})
    assert(uuid(result.id), "Immich did not return an album ID")
    return result.id
end

function Immich:plan(asset, mark)
    local id = asset.id
    assert(uuid(id), "Invalid asset ID")
    local item = self:api("GET", "/assets/" .. id)
    assert(item.id == id and item.isTrashed == false, "Asset is unavailable or already trashed")
    local plan = {id = id, mark = mark, additions = {}}
    local members = self:membership(id)
    local albums = self:api("GET", "/albums")
    local seen = self:album_id(self.config.seen_album, albums)
    if not members[seen] then plan.additions[#plan.additions + 1] = seen end
    if mark == "favorite" then
        local collection = self:album_id(self.config.collection_album, albums)
        if not members[collection] then plan.additions[#plan.additions + 1] = collection end
    end
    return plan
end

function Immich:trash(id, reverse)
    local item = self:api("GET", "/assets/" .. id)
    assert(item.id == id and type(item.isTrashed) == "boolean", "Asset trash status unavailable")
    if item.isTrashed == not reverse then return end
    if reverse then
        self:api("POST", "/trash/restore/assets", {ids = {id}})
    else
        self:api("DELETE", "/assets", {ids = {id}, force = false})
    end
    local updated = self:api("GET", "/assets/" .. id)
    assert(updated.id == id and updated.isTrashed == not reverse, "Immich did not confirm the trash operation")
end

function Immich:update_membership(id, album, remove)
    assert(uuid(album), "Invalid album ID")
    local members = self:membership(id)
    if (members[album] ~= nil) == not remove then return end
    self:api(remove and "DELETE" or "PUT", "/albums/" .. album .. "/assets", {ids = {id}})
    members = self:membership(id)
    assert((members[album] ~= nil) == not remove, "Immich did not confirm the album change")
end

function Immich:apply(plan, reverse)
    local id = plan.id
    assert(uuid(id), "Invalid transaction asset ID")
    if plan.mark == "delete" and reverse then self:trash(id, true) end
    if plan.mark ~= "delete" or reverse then
        for _, album in ipairs(plan.additions) do self:update_membership(id, album, reverse) end
    end
    if plan.mark == "delete" and not reverse then self:trash(id, false) end
    return true
end

return {new = Immich.new, read_config = read_config, uuid = uuid}
