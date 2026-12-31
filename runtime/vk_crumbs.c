// GPU breadcrumbs for a lost device (vk.h vk_crumb). VK_AMD_buffer_marker writes a 32-bit code into a buffer from
// the command stream: at TOP_OF_PIPE once the command processor reaches the marker, at BOTTOM_OF_PIPE once every
// command before it has finished. Each crumb writes both, into two words of one host-coherent buffer, so after a
// device loss word 0 names the newest point the GPU reached and word 1 the newest point it had finished: the hang lies
// between them. A code is the crumb kind in the top 4 bits and its number in the low 28. The markers cost two small
// writes per crumb, and crumbs mark submissions, upload batches, ASTC chunks and presents, not draws.
//
// Pass marks (vk.h vk_pass_mark_begin) use words 2 and 3 of the same buffer: the replay marks the start and the end of
// every render pass and dispatch, and a ring of records says what each mark was. The design follows Savage Wind
// Recomp's GPU checkpoints (refs/SavageWindRecomp runtime/nvn/vulkan/exec.c ck_mark and vk_checkpoints_report: a mark
// per pass and dispatch, numbers in a ring of 4096, text only at the device loss); the code is ours. Where the driver
// has no marker extension (Intel, Adreno), the same ring is filled host-side only: no GPU writes, and a device-loss
// report then names the last fully recorded pass instead of nothing.
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "cfg.h"
#include "host.h"
#include "platform/platform.h"
#include "vk.h"
#include "platform/platform.h"

static PFN_vkCmdWriteBufferMarkerAMD write_marker;
static VkBuffer buf;
static VmaAllocation alloc;
static volatile uint32_t *words;   // 0, 1: crumbs; 2, 3: pass marks

// Pass marks (below)
int vk_pass_marks_on;
static int pm_amd;                          // marks into words 2 and 3
static int pm_host;                         // host-side recording only: no GPU marker enabled
static PlatMutex host_lock = PLAT_MUTEX_INIT;
static VkPassMark host_last;   // last fully recorded mark, copied under host_lock
static PFN_vkCmdSetCheckpointNV set_checkpoint;
static void pass_marks_init(VkCtx *c);
static void pass_times_init(VkCtx *c);
static void pass_times_poll(void);
static VkQueryPool pt_pool;                 // TOTK_PASS_TIMES: two timestamps per mark slot
static uint32_t pt_owner[VK_PASS_MARKS];    // the mark whose timestamps the slot holds until read back (0: free)

static void buffer_init(VkCtx *c) {
    write_marker = (PFN_vkCmdWriteBufferMarkerAMD)vkGetDeviceProcAddr(c->device, "vkCmdWriteBufferMarkerAMD");
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = 16,
                             .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    VmaAllocationCreateInfo ai = {.usage = VMA_MEMORY_USAGE_AUTO_PREFER_HOST,
                                  .flags = VMA_ALLOCATION_CREATE_HOST_ACCESS_RANDOM_BIT | VMA_ALLOCATION_CREATE_MAPPED_BIT,
                                  .requiredFlags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT};
    VmaAllocationInfo info;
    if (!write_marker || vmaCreateBuffer(c->vma, &bi, &ai, &buf, &alloc, &info) != VK_SUCCESS) {
        rt_log("vk: GPU breadcrumbs unavailable");
        write_marker = NULL;
        return;
    }
    words = info.pMappedData;
    words[0] = words[1] = words[2] = words[3] = 0;
    rt_log("vk: GPU breadcrumbs on (VK_AMD_buffer_marker)");
}

void vk_crumbs_init(VkCtx *c) {
    if (c->has_buffer_marker) buffer_init(c);
    pass_marks_init(c);
}

void vk_crumbs_release(void) {
    VkCtx *c = vk_ctx();
    if (buf && c) vmaDestroyBuffer(c->vma, buf, alloc);
    buf = VK_NULL_HANDLE, alloc = NULL, words = NULL, write_marker = NULL;
    vk_pass_marks_on = pm_amd = pm_host = 0, host_last = (VkPassMark){0}, set_checkpoint = NULL;
}

void vk_crumb(VkCommandBuffer cb, int kind, uint64_t n) {
    if (!write_marker || !cb) return;
    uint32_t code = (uint32_t)kind << 28 | (uint32_t)(n & 0x0fffffff);
    write_marker(cb, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, buf, 0, code);
    write_marker(cb, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, buf, 4, code);
}

static void describe(uint32_t code, char *o, size_t size) {
    static const char *const kinds[] = {"nothing", "the start of a part of submission", "the end of submission",
                                        "the start of upload batch", "the end of upload batch",
                                        "ASTC decode chunk", "the start of present",
                                        "the end of present"};
    unsigned k = code >> 28;
    if (!code) snprintf(o, size, "nothing yet");
    else if (k < sizeof kinds / sizeof *kinds) snprintf(o, size, "%s %u", kinds[k], code & 0x0fffffff);
    else snprintf(o, size, "unknown code %#x", code);
}

void vk_crumbs_report(void) {
    if (!words) return;
    char reached[96], finished[96];
    describe(words[0], reached, sizeof reached);
    describe(words[1], finished, sizeof finished);
    rt_log("vk: GPU breadcrumbs: the GPU last reached %s; everything before %s had finished", reached, finished);
}

// A crash report (main.c crash_handler) shows where the GPU stood too: a GPU that had stopped mid-submission points at
// a hang, one that finished everything at a CPU-side crash. Two reads of mapped memory, no driver call.
void gfx_crash_log(void) { vk_crumbs_report(); }
// ---- pass marks

// Cost per pass or dispatch: about twenty stores into the ring and two commands, one at the start and one at the end,
// each a marker write or a checkpoint. Per draw nothing, except that the branch of vk_exec_draw.c prepare_draw that
// records changed pipeline state also notes the shaders of a pass's first draw. A full barrier already precedes every
// pass and dispatch (vk_exec.c vk_exec_pass_begin, vk_exec_draw.c op_dispatch), so the end-of-pipe write adds no wait.
static VkPassMark ring[VK_PASS_MARKS];
static uint32_t seq;                        // marks made (atomic: the recording threads of a chunked replay)

// TOTK_PASS_CRUMBS: unset, buffer marks on an AMD GPU; 1, buffer marks on any vendor and NVIDIA checkpoints; 0,
// neither. AMD's driver is where the marks cost nothing and answer a hang report; elsewhere they stay off unless asked.
int vk_pass_marks_want_nv(void) {
    const char *e = cfg_get("TOTK_PASS_CRUMBS");
    return e && *e && strcmp(e, "0") != 0;
}

static void pass_marks_init(VkCtx *c) {
    const char *e = cfg_get("TOTK_PASS_CRUMBS");
    int off = e && !strcmp(e, "0");
    int asked = e && *e && strcmp(e, "0") != 0;
    set_checkpoint = c->has_nv_checkpoints
                         ? (PFN_vkCmdSetCheckpointNV)vkGetDeviceProcAddr(c->device, "vkCmdSetCheckpointNV") : NULL;
    pm_amd = !off && (vk_caps.amd || asked) && write_marker && words;
    pass_times_init(c);
    // Without a GPU marker the replay still records each pass into the host ring, so a device-loss report on a driver
    // with no marker extension (Intel, Adreno) names the last fully recorded pass instead of nothing.
    pm_host = !off && !pm_amd && !set_checkpoint;
    vk_pass_marks_on = pm_amd || set_checkpoint || pt_pool;
    if (vk_pass_marks_on)
        rt_log("vk: pass marks on (%s%s%s; TOTK_PASS_CRUMBS=0 turns them off%s)", pm_amd ? "VK_AMD_buffer_marker" : "",
               pm_amd && set_checkpoint ? " and " : "", set_checkpoint ? "VK_NV_device_diagnostic_checkpoints" : "",
               set_checkpoint ? "" : ", =1 adds NVIDIA checkpoints where the driver has them");
    else if (off)
        rt_log("vk: pass marks off (TOTK_PASS_CRUMBS=0)");
    else if (pm_host)
        rt_log("vk: pass marks: host-side recording on (no GPU marker enabled; a device-loss report names the "
               "pass being recorded; TOTK_PASS_CRUMBS=0 turns them off)");
    else
        rt_log("vk: pass marks off (no VK_AMD_buffer_marker; TOTK_PASS_CRUMBS=1 asks for NVIDIA checkpoints)");
}

void vk_pass_mark_cmd(VkCommandBuffer cb, uint32_t id, int end) {
    if (pm_amd)
        write_marker(cb, end ? VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, buf,
                     end ? 12 : 8, id);
    if (set_checkpoint) set_checkpoint(cb, (const void *)(uintptr_t)((uint64_t)id << 1 | (end != 0)));
    uint32_t slot = id & (VK_PASS_MARKS - 1);
    if (pt_pool && __atomic_load_n(&pt_owner[slot], __ATOMIC_ACQUIRE) == id)
        vkCmdWriteTimestamp(cb, end ? VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, pt_pool,
                            2 * slot + (end != 0));
}

VkPassMark *vk_pass_mark_begin(VkCommandBuffer cb, int kind, uint64_t fence) {
    if ((!vk_pass_marks_on && !pm_host) || !cb) return NULL;
    uint32_t id = __atomic_add_fetch(&seq, 1, __ATOMIC_RELAXED);   // the recording threads of a chunked replay
    if (!id) id = __atomic_add_fetch(&seq, 1, __ATOMIC_RELAXED);   // 0 means no mark
    VkPassMark *m = &ring[id & (VK_PASS_MARKS - 1)];
    if (pt_pool) {
        if (!(id & 63)) pass_times_poll();
        uint32_t *o = &pt_owner[id & (VK_PASS_MARKS - 1)];
        if (!*o) __atomic_store_n(o, id, __ATOMIC_RELEASE);   // a slot still unread from the last lap: this mark untimed
    }
    m->id = id, m->kind = (uint8_t)kind, m->fence = fence, m->draws = UINT32_MAX;
    if (vk_pass_marks_on) rec_pass_mark(cb, id, 0);
    return m;
}

void vk_pass_mark_end(VkCommandBuffer cb, const VkPassMark *m) {
    if (!m || !cb) return;
    if (vk_pass_marks_on) rec_pass_mark(cb, m->id, 1);
    else if (pm_host) {
        // A loss can be reported on another thread while the recorder fills the next ring slot.
        plat_mutex_lock(&host_lock);
        host_last = *m;
        plat_mutex_unlock(&host_lock);
    }
}

int vk_pass_marks_read(uint32_t *started, uint32_t *finished) {
    if (!pm_amd) return 0;
    *started = words[2], *finished = words[3];
    return 1;
}

const VkPassMark *vk_pass_mark_record(uint32_t id) {
    const VkPassMark *m = &ring[id & (VK_PASS_MARKS - 1)];
    return id && m->id == id ? m : NULL;
}

// The first 8 bytes of the shader's input id (gfx_shader.c), the start of its stored input's name <cache>/in/<id>.in.
static unsigned long long shader_id(const GfxShader *s) {
    if (!s) return 0;
    const uint8_t *iid = gfx_shader_input_id(s);
    unsigned long long v = 0;
    for (int i = 0; i < 8; i++) v = v << 8 | iid[i];
    return v;
}

static void describe_rec(const VkPassMark *m, char *o, size_t size);
static void describe_mark(uint32_t id, char *o, size_t size) {
    const VkPassMark *m = vk_pass_mark_record(id);
    if (!id) {
        snprintf(o, size, "nothing yet");
        return;
    }
    if (!m) {
        snprintf(o, size, "no record (a later mark took its slot)");
        return;
    }
    describe_rec(m, o, size);
}

static void describe_rec(const VkPassMark *m, char *o, size_t size) {
    if (m->kind == VK_MARK_DISPATCH) {
        snprintf(o, size, "dispatch %u of submission %llu: %ux%ux%u groups%s, cs %016llx", m->step,
                 (unsigned long long)m->fence, m->w, m->h, m->d, m->w ? "" : " (indirect)", shader_id(m->first[0]));
        return;
    }
    size_t n = (size_t)snprintf(o, size, "pass %u of submission %llu: %ux%u, %u layer%s, colour formats", m->step,
                                (unsigned long long)m->fence, m->w, m->h, m->d, m->d == 1 ? "" : "s");
    for (int i = 0; i < m->ncolor && i < 8 && n < size; i++)
        n += (size_t)snprintf(o + n, size - n, "%s%d", i ? "," : " ", (int)m->color[i]);
    if (!m->ncolor && n < size) n += (size_t)snprintf(o + n, size - n, " none");
    if (n < size) n += (size_t)snprintf(o + n, size - n, ", depth format %d", (int)m->depth);
    if (n >= size) return;
    if (m->draws == UINT32_MAX)
        snprintf(o + n, size - n, ", still recording; first draw vs %016llx fs %016llx", shader_id(m->first[0]),
                 shader_id(m->first[1]));
    else if (!m->draws)
        snprintf(o + n, size - n, ", no draws");
    else
        snprintf(o + n, size - n, ", %u draws; first vs %016llx fs %016llx, last vs %016llx fs %016llx", m->draws,
                 shader_id(m->first[0]), shader_id(m->first[1]), shader_id(m->last[0]), shader_id(m->last[1]));
}

void vk_pass_marks_format(const char *source, uint32_t started, uint32_t finished, char *o, size_t size) {
    char a[640], b[640];
    describe_mark(started, a, sizeof a);
    describe_mark(finished, b, sizeof b);
    snprintf(o, size,
             "vk: pass marks (%s, %u made): the GPU last started mark %u and last finished mark %u\n"
             "vk:   last started %u: %s\n"
             "vk:   last finished %u: %s",
             source, (unsigned)seq, (unsigned)started, (unsigned)finished, (unsigned)started, a, (unsigned)finished, b);
}

static void log_lines(char *t) {
    for (char *line = t, *nl; line && *line; line = nl ? nl + 1 : NULL) {
        nl = strchr(line, '\n');
        if (nl) *nl = 0;
        rt_log("%s", line);
    }
}

// vkGetQueueCheckpointData2NV, else vkGetQueueCheckpointDataNV, on the graphics queue (the replay's): one entry per
// stage with the last checkpoint that stage executed. A checkpoint is the mark's id times 2, plus 1 at its end, so the
// top-of-pipe entry names the last start or end the GPU reached, and the bottom-of-pipe entry the last one before which
// everything had finished: at a start, that is the end of the mark before it.
static void nv_report(void) {
    VkCtx *c = vk_ctx();
    if (!c || !set_checkpoint) return;
    PFN_vkGetQueueCheckpointData2NV get2 =
        (PFN_vkGetQueueCheckpointData2NV)vkGetDeviceProcAddr(c->device, "vkGetQueueCheckpointData2NV");
    PFN_vkGetQueueCheckpointDataNV get1 =
        (PFN_vkGetQueueCheckpointDataNV)vkGetDeviceProcAddr(c->device, "vkGetQueueCheckpointDataNV");
    enum { MAXN = 32 };
    uint64_t stage[MAXN], marker[MAXN];
    uint32_t n = 0;
    if (get2) {
        VkCheckpointData2NV d[MAXN];
        get2(c->gfx_queue, &n, NULL);
        if (n > MAXN) n = MAXN;
        for (uint32_t i = 0; i < n; i++) d[i] = (VkCheckpointData2NV){.sType = VK_STRUCTURE_TYPE_CHECKPOINT_DATA_2_NV};
        get2(c->gfx_queue, &n, d);
        for (uint32_t i = 0; i < n; i++) stage[i] = d[i].stage, marker[i] = (uint64_t)(uintptr_t)d[i].pCheckpointMarker;
    } else if (get1) {
        VkCheckpointDataNV d[MAXN];
        get1(c->gfx_queue, &n, NULL);
        if (n > MAXN) n = MAXN;
        for (uint32_t i = 0; i < n; i++) d[i] = (VkCheckpointDataNV){.sType = VK_STRUCTURE_TYPE_CHECKPOINT_DATA_NV};
        get1(c->gfx_queue, &n, d);
        for (uint32_t i = 0; i < n; i++) stage[i] = d[i].stage, marker[i] = (uint64_t)(uintptr_t)d[i].pCheckpointMarker;
    } else {
        rt_log("vk: pass marks: no vkGetQueueCheckpointDataNV entry point");
        return;
    }
    uint32_t started = 0, finished = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t id = (uint32_t)(marker[i] >> 1);
        int end = (int)(marker[i] & 1);
        rt_log("vk: checkpoint of stage %#llx: the %s of mark %u", (unsigned long long)stage[i], end ? "end" : "start", id);
        if (stage[i] == VK_PIPELINE_STAGE_2_TOP_OF_PIPE_BIT) started = id;
        if (stage[i] == VK_PIPELINE_STAGE_2_BOTTOM_OF_PIPE_BIT) finished = end ? id : id ? id - 1 : 0;
    }
    if (!n) rt_log("vk: pass marks: the driver reported no checkpoints");
    char t[2048];
    vk_pass_marks_format("VK_NV_device_diagnostic_checkpoints", started, finished, t, sizeof t);
    log_lines(t);
}

void vk_pass_marks_report(void) {
    if (!vk_pass_marks_on) {
        if (pm_host) {
            plat_mutex_lock(&host_lock);
            VkPassMark m = host_last;
            plat_mutex_unlock(&host_lock);
            if (m.id)
                rt_log("vk: pass marks: last host recording was mark %u (%s %u of submission %llu, %ux%ux%u). "
                       "GPU progress unknown", m.id, m.kind == VK_MARK_DISPATCH ? "dispatch" : "pass", m.step,
                       (unsigned long long)m.fence, m.w, m.h, m.d);
            else
                rt_log("vk: pass marks: no completed host recording yet");
        }
        return;
    }
    uint32_t started, finished;
    char t[2048];
    if (vk_pass_marks_read(&started, &finished)) {
        vk_pass_marks_format("VK_AMD_buffer_marker", started, finished, t, sizeof t);
        log_lines(t);
    }
    nv_report();
}

// ---- pass times (TOTK_PASS_TIMES=1, diagnostics)
// A timestamp at the start (TOP_OF_PIPE) and at the end (BOTTOM_OF_PIPE) of every pass and dispatch, next to its pass
// marks, into a query pool with a pair per mark slot. A full barrier precedes every pass and dispatch, so the pair
// measures that pass alone. The replay thread reads finished pairs back every 64 marks (no wait: a submission whose
// fence is done has its results), resets them on the host (hostQueryReset) and sums them by what the pass is: kind,
// size, first fragment (or compute) shader. Every 2 s the log gets the 8 costliest kinds with their GPU ms per second,
// which names the pass behind a view that costs the GPU far more than the rest of the game.
enum { PT_KINDS = 512, PT_TOP = 8 };
typedef struct { uint64_t key, ns, n, max_ns; VkPassMark rec; } PtKind;
static PtKind pt_kind[PT_KINDS];
static uint32_t pt_read = 1;                // the next mark to read back
static uint64_t pt_mask, pt_since;
static double pt_ns_per_tick;

static void pass_times_init(VkCtx *c) {
    if (pt_pool || !rt_knob("PASS_TIMES", "0")) return;
    VkPhysicalDeviceVulkan12Features f12 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES};
    VkPhysicalDeviceFeatures2 f2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &f12};
    vkGetPhysicalDeviceFeatures2(c->phys, &f2);
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(c->phys, &nq, NULL);
    VkQueueFamilyProperties qp[16];
    if (nq > 16) nq = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(c->phys, &nq, qp);
    uint32_t bits = c->gfx_family < nq ? qp[c->gfx_family].timestampValidBits : 0;
    VkQueryPoolCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_TIMESTAMP,
                                .queryCount = 2 * VK_PASS_MARKS};
    if (!f12.hostQueryReset || !bits || vkCreateQueryPool(c->device, &qi, NULL, &pt_pool) != VK_SUCCESS) {
        rt_log("vk: TOTK_PASS_TIMES: no hostQueryReset or no timestamps on the queue; passes not timed");
        pt_pool = VK_NULL_HANDLE;
        return;
    }
    vkResetQueryPool(c->device, pt_pool, 0, 2 * VK_PASS_MARKS);
    pt_mask = bits >= 64 ? ~0ull : (1ull << bits) - 1;
    pt_ns_per_tick = c->props.limits.timestampPeriod;
    pt_since = plat_now_ns();
    rt_log("vk: TOTK_PASS_TIMES: every pass and dispatch timed on the GPU; the costliest kinds logged every 2 s");
}

static uint64_t pt_key(const VkPassMark *m) {
    uint64_t k = (uint64_t)m->kind * 0x9e3779b97f4a7c15ull ^ ((uint64_t)m->w << 32 | m->h) * 0xff51afd7ed558ccdull;
    const GfxShader *s = m->kind == VK_MARK_DISPATCH ? m->first[0] : m->first[1];
    return (k ^ shader_id(s) ^ (uint64_t)m->ncolor << 56) | 1;
}

static void pt_add(const VkPassMark *m, uint64_t ns) {
    uint64_t key = pt_key(m);
    for (uint32_t i = (uint32_t)key & (PT_KINDS - 1), tries = 0; tries < PT_KINDS; i = (i + 1) & (PT_KINDS - 1), tries++) {
        PtKind *k = &pt_kind[i];
        if (k->key && k->key != key) continue;
        if (!k->key) k->key = key, k->rec = *m;
        k->ns += ns, k->n++;
        if (ns > k->max_ns) k->max_ns = ns, k->rec = *m;
        return;
    }
}

static void pt_report(uint64_t now) {
    double secs = (double)(now - pt_since) / 1e9, total = 0;
    PtKind *top[PT_TOP] = {0};
    for (int i = 0; i < PT_KINDS; i++) {
        PtKind *k = &pt_kind[i];
        if (!k->key) continue;
        total += (double)k->ns;
        for (int j = 0; j < PT_TOP; j++)
            if (!top[j] || k->ns > top[j]->ns) {
                memmove(&top[j + 1], &top[j], (PT_TOP - 1 - j) * sizeof *top);
                top[j] = k;
                break;
            }
    }
    rt_log("vk: pass times over %.1f s: %.1f ms of GPU per second in passes and dispatches; the costliest kinds:", secs,
           total / 1e6 / secs);
    for (int j = 0; j < PT_TOP && top[j]; j++) {
        char d[640];
        describe_rec(&top[j]->rec, d, sizeof d);
        rt_log("vk:   %5.1f ms/s, %llu times, avg %.2f ms, max %.2f ms: %s", (double)top[j]->ns / 1e6 / secs,
               (unsigned long long)top[j]->n, (double)top[j]->ns / 1e6 / (double)top[j]->n,
               (double)top[j]->max_ns / 1e6, d);
    }
    memset(pt_kind, 0, sizeof pt_kind);
    pt_since = now;
}

static void pass_times_poll(void) {
    VkCtx *c = vk_ctx();
    uint64_t done = vk_sync_fence_done();
    for (; seq - pt_read >= VK_PASS_MARKS - 64; pt_read++) {   // fell nearly a lap behind: drop the oldest
        uint32_t slot = pt_read & (VK_PASS_MARKS - 1);
        if (pt_read && pt_owner[slot] == pt_read) {
            vkResetQueryPool(c->device, pt_pool, 2 * slot, 2);
            __atomic_store_n(&pt_owner[slot], 0, __ATOMIC_RELEASE);
        }
    }
    for (; pt_read != seq; pt_read++) {
        if (!pt_read) continue;
        uint32_t slot = pt_read & (VK_PASS_MARKS - 1);
        const VkPassMark *m = &ring[slot];
        if (pt_owner[slot] != pt_read) continue;   // untimed
        if (m->id != pt_read || m->fence > done) break;
        uint64_t t[2];
        VkResult r = vkGetQueryPoolResults(c->device, pt_pool, 2 * slot, 2, sizeof t, t, sizeof t[0],
                                           VK_QUERY_RESULT_64_BIT);
        if (r == VK_NOT_READY) break;
        if (r == VK_SUCCESS && (m->kind == VK_MARK_DISPATCH || m->draws != UINT32_MAX)) {
            uint64_t s = t[0] & pt_mask, e = t[1] & pt_mask;
            if (e >= s) pt_add(m, (uint64_t)((double)(e - s) * pt_ns_per_tick));
        }
        vkResetQueryPool(c->device, pt_pool, 2 * slot, 2);
        __atomic_store_n(&pt_owner[slot], 0, __ATOMIC_RELEASE);
    }
    uint64_t now = plat_now_ns();
    if (now - pt_since >= 2000000000ull) pt_report(now);
}
