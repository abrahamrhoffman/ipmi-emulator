/*
 * OpenIPMI 2.0.39 ipmi_sim module. Both LAN+ and guest KCS reach these
 * handlers. The external worker owns the VM, boot flags and power transitions.
 * Build against the very same source as ipmi_sim (bmc.h is a private ABI).
 */
#include <arpa/inet.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <OpenIPMI/ipmi_err.h>
#include <OpenIPMI/ipmi_msgbits.h>
#include "bmc.h"

#define ANSWER_SIZE 96
#define CONTROL_SOCKET "/state/run/control.sock"

/* Bound all I/O since the simulator's event loop also serves LAN and SOL. */
static int query(const char *request, char reply[ANSWER_SIZE])
{
    struct sockaddr_un peer = { .sun_family = AF_UNIX, .sun_path = CONTROL_SOCKET };
    struct timeval timeout = { .tv_sec = 1 };
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    int rc = IPMI_DESTINATION_UNAVAILABLE_CC;
    size_t used = 0, size = strlen(request);

    if (fd < 0)
        return rc;
    if (setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) ||
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) ||
        connect(fd, (struct sockaddr *)&peer, sizeof(peer)) ||
        send(fd, request, size, MSG_NOSIGNAL) != (ssize_t)size)
        goto done;
    while (used < ANSWER_SIZE - 1) {
        ssize_t n = recv(fd, reply + used, ANSWER_SIZE - 1 - used, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR)
                continue;
            break;
        }
        used += (size_t)n;
        if (reply[used - 1] == '\n') {
            reply[used - 1] = 0;
            rc = !strncmp(reply, "ERR", 3) ? IPMI_NOT_SUPPORTED_IN_PRESENT_STATE_CC : 0;
            break;
        }
    }
done:
    close(fd);
    return rc;
}

static int change(const char *request)
{
    char reply[ANSWER_SIZE];
    int rc = query(request, reply);
    return rc ? rc : (strcmp(reply, "OK") ? IPMI_UNKNOWN_ERR_CC : 0);
}

static int chassis(msg_t *msg, uint8_t *out, unsigned int *len)
{
    static const char *const actions[] = {
        "SET POWER OFF\n", "SET POWER ON\n", "SET POWER CYCLE\n",
        "SET POWER RESET\n", NULL, "SET POWER SOFT\n"
    };
    if (msg->cmd == IPMI_CHASSIS_CONTROL_CMD) {
        if (msg->len != 1)
            return IPMI_REQUEST_DATA_LENGTH_INVALID_CC;
        unsigned int op = msg->data[0];
        if (op >= sizeof(actions) / sizeof(actions[0]) || !actions[op])
            return IPMI_INVALID_DATA_FIELD_CC;
        return change(actions[op]);
    }
    char reply[ANSWER_SIZE];
    int rc = query("GET POWER\n", reply);
    if (rc)
        return rc;
    if (strcmp(reply, "OK 0") && strcmp(reply, "OK 1"))
        return IPMI_UNKNOWN_ERR_CC;
    out[1] = reply[3] == '1';
    out[2] = out[3] = 0;
    *len = 4;
    return 0;
}

enum { VALID = 0x80, PERSISTENT = 0x40, UEFI = 0x20 };
static const char *const devices[] = { "NONE", "PXE", "DISK" };

/* The standard executable hook discards the validity, persistence and mode
 * bits. Preserve them here for ipmitool and Ironic's raw boot parameter 5. */
static int boot_set(const uint8_t *data)
{
    unsigned int device = (data[1] >> 2) & 0x0f;
    if (!(data[0] & VALID))
        device = 0;
    if (device >= sizeof(devices) / sizeof(devices[0]))
        return IPMI_INVALID_DATA_FIELD_CC;
    char request[64];
    snprintf(request, sizeof(request), "SET BOOT %s %s %s\n", devices[device],
             data[0] & PERSISTENT ? "PERSISTENT" : "ONCE",
             data[0] & UEFI ? "UEFI" : "BIOS");
    return change(request);
}

static int boot_get(uint8_t *data)
{
    char reply[ANSWER_SIZE], device[9], lifetime[12], mode[9], extra;
    int rc = query("GET BOOT\n", reply);
    if (rc)
        return rc;
    if (sscanf(reply, "OK %8s %11s %8s %c", device, lifetime, mode, &extra) != 3 ||
        (strcmp(lifetime, "PERSISTENT") && strcmp(lifetime, "ONCE")) ||
        (strcmp(mode, "UEFI") && strcmp(mode, "BIOS")))
        return IPMI_UNKNOWN_ERR_CC;
    memset(data, 0, 5);
    for (unsigned int i = 0; i < sizeof(devices) / sizeof(devices[0]); ++i) {
        if (!strcmp(device, devices[i])) {
            if (i) {
                data[0] = VALID | (!strcmp(lifetime, "PERSISTENT") ? PERSISTENT : 0)
                                | (!strcmp(mode, "UEFI") ? UEFI : 0);
                data[1] = i << 2;
            }
            return 0;
        }
    }
    return IPMI_UNKNOWN_ERR_CC;
}

static int boot_options(msg_t *msg, uint8_t *out, unsigned int *len)
{
    /* One module instance per process and one emulated MC per instance. */
    static uint8_t progress, clearing, ack;
    static const uint8_t sizes[] = { 1, 0, 0, 1, 2, 5 };
    int setting = msg->cmd == IPMI_SET_SYSTEM_BOOT_OPTIONS_CMD;
    if (!msg->len)
        return IPMI_REQUEST_DATA_LENGTH_INVALID_CC;
    unsigned int param = msg->data[0] & 0x7f;
    if (param >= sizeof(sizes) || !sizes[param])
        return 0x80; /* unsupported parameter */
    if (setting) {
        if (msg->len != (unsigned int)sizes[param] + 1)
            return IPMI_REQUEST_DATA_LENGTH_INVALID_CC;
        const uint8_t *data = msg->data + 1;
        switch (param) {
        case 0: /* Commands are applied immediately, commit is a no-op. */
            if (data[0] > 2)
                return IPMI_INVALID_DATA_FIELD_CC;
            progress = data[0] == 1;
            break;
        case 3: clearing = data[0] & 0x1f; break;
        case 4: ack = (ack & ~data[0]) | (data[1] & data[0]); break;
        case 5: return boot_set(data);
        }
    } else {
        if (msg->len != 3)
            return IPMI_REQUEST_DATA_LENGTH_INVALID_CC;
        out[1] = 1; /* parameter version */
        if (msg->data[0] & 0x80) {
            *len = 2;
            return 0;
        }
        out[2] = param;
        *len = 3 + sizes[param];
        switch (param) {
        case 0: out[3] = progress; break;
        case 3: out[3] = clearing; break;
        case 4: out[3] = 0; out[4] = ack; break;
        case 5: return boot_get(out + 3);
        }
    }
    return 0;
}

static void handle(lmc_data_t *mc, msg_t *msg, uint8_t *out, unsigned int *len, void *opaque)
{
    (void)opaque;
    *len = 1;
    if (msg->netfn == IPMI_CHASSIS_NETFN) {
        if (msg->cmd == IPMI_GET_CHASSIS_STATUS_CMD || msg->cmd == IPMI_CHASSIS_CONTROL_CMD)
            out[0] = chassis(msg, out, len);
        else
            out[0] = boot_options(msg, out, len);
    } else if (msg->netfn == IPMI_APP_NETFN &&
               (msg->cmd == IPMI_GET_DEVICE_GUID_CMD || msg->cmd == IPMI_GET_SYSTEM_GUID_CMD)) {
        out[0] = 0;
        memcpy(out + 1, mc->guid, 16);
        *len = 17;
    } else {
        /* VM guests, including IPA, must never manage BMC credentials or
         * host networking through KCS. LAN administrators use mounted secrets. */
        out[0] = IPMI_INSUFFICIENT_PRIVILEGE_CC;
    }
    if (out[0])
        *len = 1;
}

void ipmi_sim_module_post_init(sys_data_t *sys)
{
    static const uint8_t cmds[][2] = {
        {IPMI_CHASSIS_NETFN, IPMI_CHASSIS_CONTROL_CMD},
        {IPMI_CHASSIS_NETFN, IPMI_GET_CHASSIS_STATUS_CMD},
        {IPMI_CHASSIS_NETFN, IPMI_SET_SYSTEM_BOOT_OPTIONS_CMD},
        {IPMI_CHASSIS_NETFN, IPMI_GET_SYSTEM_BOOT_OPTIONS_CMD},
        {IPMI_APP_NETFN, IPMI_GET_DEVICE_GUID_CMD},
        {IPMI_APP_NETFN, IPMI_GET_SYSTEM_GUID_CMD},
        {IPMI_APP_NETFN, IPMI_SET_USER_ACCESS_CMD},
        {IPMI_APP_NETFN, IPMI_SET_USER_NAME_CMD},
        {IPMI_APP_NETFN, IPMI_SET_USER_PASSWORD_CMD},
        {IPMI_APP_NETFN, IPMI_SET_CHANNEL_ACCESS_CMD},
        {IPMI_TRANSPORT_NETFN, IPMI_SET_LAN_CONFIG_PARMS_CMD},
        {IPMI_STORAGE_NETFN, IPMI_WRITE_FRU_DATA_CMD},
    };
    lmc_data_t *mc = sys->ipmb_addrs[0x20];
    if (!mc || !mc->channels[1] || !mc->guid_set)
        goto failed;
    lanserv_data_t *lan = mc->channels[1]->chan_info;
    uint8_t *mac = lan->lanparm.mac_addr;
    if (!getenv("IPMI_ADDRESS") || !getenv("IPMI_MAC") ||
        inet_pton(AF_INET, getenv("IPMI_ADDRESS"), lan->lanparm.ip_addr) != 1 ||
        sscanf(getenv("IPMI_MAC"), "%hhx:%hhx:%hhx:%hhx:%hhx:%hhx",
               &mac[0], &mac[1], &mac[2], &mac[3], &mac[4], &mac[5]) != 6)
        goto failed;
    lan->lanparm.ip_addr_src = 1;
    memset(lan->lanparm.subnet_mask, 0xff, 3);
    /* ipmi_sim tracks SEL time as an offset from the host's monotonic clock. */
    struct timeval real, mono;
    if (sys->get_real_time(sys, &real) || sys->get_monotonic_time(sys, &mono))
        goto failed;
    mc->sel.time_offset = real.tv_sec - mono.tv_sec;
    mc->main_sdrs.time_offset = mc->sel.time_offset;
    if (!mc->sol.solparm.bitrate_nonv)
        mc->sol.solparm.bitrate_nonv = mc->sol.solparm.default_bitrate;
    if (!mc->sol.solparm.bitrate)
        mc->sol.solparm.bitrate = mc->sol.solparm.bitrate_nonv;
    for (size_t i = 0; i < sizeof(cmds) / sizeof(cmds[0]); ++i)
        if (ipmi_emu_register_cmd_handler(mc->emu, cmds[i][0], cmds[i][1], handle, NULL))
            goto failed;
    return;
failed:
    fputs("Failed to attach IPMI lab handlers\n", stderr);
    exit(EXIT_FAILURE);
}
