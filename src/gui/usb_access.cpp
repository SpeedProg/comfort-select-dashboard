#include "gui/usb_access.hpp"

#include <filesystem>

#ifdef __linux__
#include <unistd.h>

#include <cerrno>
#include <format>
#include <fstream>
#include <string>
#include <string_view>
#include <system_error>
#endif

namespace comfort_select {

#ifdef __linux__
namespace {
constexpr std::string_view scale_vendor = "222d";
constexpr std::string_view scale_product = "0001";

auto read_attribute(const std::filesystem::path& device, std::string_view name) -> std::string {
    std::ifstream file(device / name);
    std::string value;
    file >> value;
    return value;
}

auto read_number(const std::filesystem::path& device, std::string_view name) -> int {
    std::ifstream file(device / name);
    int value = 0;
    file >> value;
    return value;
}
}  // namespace

auto check_usb_access(const std::filesystem::path& root) -> UsbAccess {
    std::error_code error;
    std::filesystem::directory_iterator devices(root / "sys/bus/usb/devices", error);
    if (error) {
        return UsbAccess::Unknown;
    }

    for (; devices != std::filesystem::directory_iterator(); devices.increment(error)) {
        auto const& device = devices->path();
        if (read_attribute(device, "idVendor") != scale_vendor ||
            read_attribute(device, "idProduct") != scale_product) {
            continue;
        }
        auto const node =
            root / std::format("dev/bus/usb/{:03}/{:03}", read_number(device, "busnum"),
                               read_number(device, "devnum"));
        // libusb needs to write to the device file as well.
        if (access(node.c_str(), R_OK | W_OK) == 0) {
            return UsbAccess::Granted;
        }
        return errno == EACCES ? UsbAccess::Denied : UsbAccess::Unknown;
    }
    return error ? UsbAccess::Unknown : UsbAccess::NoDevice;
}
#else
auto check_usb_access(const std::filesystem::path& /*root*/) -> UsbAccess {
    return UsbAccess::Unknown;
}
#endif

}  // namespace comfort_select
