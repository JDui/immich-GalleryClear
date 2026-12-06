local ffi = require("ffi")
local bit = require("bit")
local json = require("dkjson")
local Cache = require("cache")

ffi.cdef[[
int open(const char *, int, ...);
int close(int);
long read(int, void *, unsigned long);
long write(int, const void *, unsigned long);
int ioctl(int, unsigned long, ...);
int pipe(int *);
int fork(void);
int getpid(void);
int getppid(void);
int prctl(int, ...);
int kill(int, int);
int waitpid(int, int *, int);
void _exit(int);
struct g_pollfd { int fd; short events, revents; };
struct g_timespec { long sec, nsec; };
int poll(struct g_pollfd *, unsigned long, int);
int clock_gettime(int, struct g_timespec *);
struct g_event { long sec, usec; unsigned short type, code; int value; };
struct g_abs { int value, min, max, fuzz, flat, resolution; };
typedef struct sqlite3 sqlite3;
typedef struct sqlite3_stmt sqlite3_stmt;
int sqlite3_open(const char *, sqlite3 **);
int sqlite3_close(sqlite3 *);
const char *sqlite3_errmsg(sqlite3 *);
int sqlite3_exec(sqlite3 *, const char *, void *, void *, void *);
int sqlite3_prepare_v2(sqlite3 *, const char *, int, sqlite3_stmt **, const char **);
int sqlite3_bind_text(sqlite3_stmt *, int, const char *, int, void *);
int sqlite3_bind_blob(sqlite3_stmt *, int, const void *, int, void *);
int sqlite3_step(sqlite3_stmt *);
int sqlite3_finalize(sqlite3_stmt *);
const void *sqlite3_column_blob(sqlite3_stmt *, int);
int sqlite3_column_bytes(sqlite3_stmt *, int);
]]

local C = ffi.C
local rt = ffi.load("librt.so.1")
local function millis()
    local now = ffi.new("struct g_timespec[1]")
    assert(rt.clock_gettime(1, now) == 0, "Monotonic clock unavailable")
    return tonumber(now[0].sec) * 1000 + tonumber(now[0].nsec) / 1000000
end

local function read_file(path)
    local file = io.open(path, "rb")
    if not file then return nil end
    local data = file:read("*a")
    file:close()
    return data
end

local function write_file(path, content)
    local file = assert(io.open(path, "wb"))
    assert(file:write(content))
    assert(file:close())
end

local Store = {}
Store.__index = Store

function Store.open(path, cache_dir)
    local db = ffi.load("libsqlite3.so.0")
    local slot = ffi.new("sqlite3 *[1]")
    local rc = db.sqlite3_open(path, slot)
    local self = setmetatable({db = db, handle = slot[0]}, Store)
    self:check(rc)
    self.handle = ffi.gc(slot[0], db.sqlite3_close)
    self.cache = Cache.new(cache_dir)
    self:check(db.sqlite3_exec(self.handle, [[
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS sessions (account TEXT PRIMARY KEY, state TEXT NOT NULL);
    ]], nil, nil, nil))
    if self:statement("SELECT name FROM sqlite_master WHERE type='table' AND name='previews'") then
        -- Preserve the most recent undo previews before reclaiming database pages.
        for index = Cache.slots - 1, 0, -1 do
            local key = self:statement("SELECT key FROM previews WHERE length(data) <= CAST(? AS INTEGER)"
                .. " ORDER BY rowid DESC LIMIT 1 OFFSET " .. index, tostring(Cache.limit))
            if key then
                local body = self:statement("SELECT data FROM previews WHERE key = ?", key)
                if body and not self.cache:put(key, body) then error("Could not migrate the preview cache") end
            end
        end
        self:check(db.sqlite3_exec(self.handle, "DROP TABLE previews", nil, nil, nil))
    end
    if self:statement("PRAGMA auto_vacuum") ~= "1" or tonumber(self:statement("PRAGMA freelist_count")) > 0 then
        self:check(db.sqlite3_exec(self.handle, "PRAGMA auto_vacuum=FULL; VACUUM", nil, nil, nil))
    end
    local max_pages = math.floor(2 * 1024 * 1024 / tonumber(self:statement("PRAGMA page_size")))
    local limit = tonumber(self:statement("PRAGMA max_page_count=" .. max_pages))
    assert(limit and limit <= max_pages, "Gallery database already exceeds 2 MiB")
    return self
end

function Store:check(result)
    if result ~= 0 then error("Gallery state: " .. ffi.string(self.db.sqlite3_errmsg(self.handle)), 0) end
end

function Store:statement(sql, key, content)
    local db = self.db
    local slot = ffi.new("sqlite3_stmt *[1]")
    self:check(db.sqlite3_prepare_v2(self.handle, sql, -1, slot, nil))
    local statement = ffi.gc(slot[0], db.sqlite3_finalize)
    if key then self:check(db.sqlite3_bind_text(statement, 1, key, #key, nil)) end
    if content then self:check(db.sqlite3_bind_blob(statement, 2, content, #content, nil)) end
    local rc = db.sqlite3_step(statement)
    local result
    if rc == 100 then
        result = ffi.string(db.sqlite3_column_blob(statement, 0), db.sqlite3_column_bytes(statement, 0))
        rc = db.sqlite3_step(statement)
    end
    db.sqlite3_finalize(ffi.gc(statement, nil))
    if rc ~= 101 then self:check(rc) end
    return result
end

function Store:load(account)
    local saved = self:statement("SELECT state FROM sessions WHERE account = ?", account)
    return saved and assert(json.decode(saved))
end

function Store:save(account, state)
    local packed = json.encode(state)
    assert(#packed <= 64 * 1024, "Gallery session exceeds 64 KiB")
    self:statement("INSERT OR REPLACE INTO sessions VALUES (?, ?)", account, packed)
end

function Store:preview(account, id, data)
    local key = account .. "/" .. id
    if not data then return self.cache:get(key) end
    return self.cache:put(key, data)
end

local function job_start(directory, work)
    local pipe = ffi.new("int[2]")
    assert(C.pipe(pipe) == 0, "Cannot create worker pipe")
    local parent = C.getpid()
    local seed = math.random(1, 2147483647)
    local pid = C.fork()
    if pid == 0 then
        C.close(pipe[0])
        C.prctl(1, ffi.cast("unsigned long", 15), ffi.cast("unsigned long", 0),
            ffi.cast("unsigned long", 0), ffi.cast("unsigned long", 0))
        if C.getppid() ~= parent then C._exit(1) end
        math.randomseed(seed)
        local ok, result, binary = pcall(work)
        local complete = pcall(function()
            if ok and binary then write_file(directory .. "/result.preview", binary) end
            write_file(directory .. "/result.json", json.encode({ok = ok, value = result, binary = ok and binary ~= nil}))
        end)
        C.write(pipe[1], "1", 1)
        C._exit(complete and 0 or 1)
    end
    C.close(pipe[1])
    if pid < 0 then C.close(pipe[0]); error("Cannot start network worker", 0) end
    return {fd = pipe[0], pid = pid, directory = directory, deadline = millis() + 45000}
end

local function job_finish(job, cancel)
    if cancel then C.kill(job.pid, 9) end
    C.close(job.fd)
    local result = ffi.new("int[1]")
    while C.waitpid(job.pid, result, 0) < 0 and ffi.errno() == 4 do end
    local json_path = job.directory .. "/result.json"
    local binary_path = job.directory .. "/result.preview"
    local meta = not cancel and result[0] == 0 and read_file(json_path)
    local response = meta and json.decode(meta)
    local binary = response and response.binary and read_file(binary_path)
    os.remove(json_path)
    os.remove(binary_path)
    if not response then return false, "Network worker stopped or timed out" end
    return response.ok, response.value, binary
end

local function open_device(path)
    return C.open(path, bit.bor(2048, 524288))
end

local function axis(fd, code)
    local info = ffi.new("struct g_abs[1]")
    local request = bit.bor(0x80184500, 0x40 + code)
    if C.ioctl(fd, ffi.cast("unsigned long", request), info) == 0 and info[0].max > info[0].min then
        return {min = info[0].min, max = info[0].max}
    end
end

local function grab(device, enabled)
    return C.ioctl(device.fd, 0x40044590, ffi.cast("int", enabled and 1 or 0)) == 0
end

local function inputs()
    local touch, pagepress
    for idx = 0, 31 do
        local fd = open_device("/dev/input/event" .. idx)
        if fd >= 0 then
            local name = ffi.new("char[128]")
            local known = C.ioctl(fd, ffi.cast("unsigned long", 0x80804506), name) >= 0
            local label = known and ffi.string(name) or ""
            if label == "cyttsp4_mt" and not touch then
                local x, y = axis(fd, 53), axis(fd, 54)
                if x and y then touch = {fd = fd, x = x, y = y, slot = 0} end
            elseif label == "fsr_keypad" and not pagepress then
                pagepress = {fd = fd}
            end
            if (not touch or touch.fd ~= fd) and (not pagepress or pagepress.fd ~= fd) then C.close(fd) end
        end
    end
    assert(touch, "Voyage touch device or axis range not available")
    assert(grab(touch, true), "Could not grab Voyage touch input")
    if pagepress and not grab(pagepress, true) then
        C.close(pagepress.fd)
        pagepress = nil
    end
    print(string.format("Touch axes: X %d..%d Y %d..%d. PagePress: %s",
        touch.x.min, touch.x.max, touch.y.min, touch.y.max, pagepress and "available" or "unavailable"))
    return touch, pagepress
end

local function events(device, callback)
    local event = ffi.new("struct g_event[1]")
    for _ = 1, 64 do
        if C.read(device.fd, event, ffi.sizeof(event)) ~= ffi.sizeof(event) then break end
        callback(event[0].type, event[0].code, event[0].value)
    end
end

local function poll(sources, timeout)
    local fds = ffi.new("struct g_pollfd[?]", #sources)
    for index, source in ipairs(sources) do
        fds[index - 1].fd = source.fd
        fds[index - 1].events = 1
    end
    local count = C.poll(fds, #sources, timeout)
    if count < 0 and ffi.errno() ~= 4 then error("Input poll failed") end
    if count > 0 then
        for index, source in ipairs(sources) do
            if fds[index - 1].revents ~= 0 then source.ready() end
        end
    end
end

return {
    C = C, millis = millis, read_file = read_file, write_file = write_file, Store = Store,
    job_start = job_start, job_finish = job_finish, inputs = inputs, events = events, poll = poll, grab = grab,
}
