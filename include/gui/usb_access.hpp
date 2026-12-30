#pragma once

#include <cstdint>
#include <filesystem>

namespace comfort_select {

/**
 * @brief Whether the current user can use the scale, as seen by the operating system.
 */
enum class UsbAccess : uint8_t {
    /// The scale is connected and may be opened.
    Granted,
    /// The scale is connected, but this user may not open it.
    Denied,
    /// No scale is connected.
    NoDevice,
    /// Not known, for example on systems other than Linux.
    Unknown,
};

/**
 * @brief Explains a failed connection by looking up the scale in the Linux USB device files.
 * The scale itself is not opened, so this never disturbs a running transfer.
 * @param root Directory that contains sys and dev; only tests use another one.
 * @return The access found, or Unknown on other systems.
 */
[[nodiscard]] auto check_usb_access(const std::filesystem::path& root = "/") -> UsbAccess;

}  // namespace comfort_select
