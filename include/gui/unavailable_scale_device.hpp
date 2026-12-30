#pragma once

#include <functional>
#include <string>
#include <string_view>
#include <vector>

#include "libscale/device.hpp"
#include "libscale/types.hpp"

namespace comfort_select {

/**
 * @brief Stand-in for the USB scale on systems where USB cannot be initialized.
 * Virtual machines without a USB controller are one example. It never connects, so the stored
 * measurements stay usable and a sync reports that no scale was found.
 */
class UnavailableScaleDevice final : public libscale::IScaleDevice {
   public:
    /**
     * @brief Always fails, as there is no USB support to connect through.
     * @return False.
     */
    auto connect() -> bool final {
        return false;
    }

    /**
     * @brief Does nothing, as there is never a connection.
     */
    void disconnect() final {}

    /**
     * @brief Reports the connection state.
     * @return False.
     */
    [[nodiscard]] auto is_connected() const -> bool final {
        return false;
    }

    /**
     * @brief Reads no user profiles.
     * @return Empty list.
     */
    auto read_users() -> std::vector<libscale::UserProfile> final {
        return {};
    }

    /**
     * @brief Reads no measurements.
     * @return Empty list.
     */
    auto read_measurements(const std::string& /*device_user_id*/)
        -> std::vector<libscale::RawMeasurement> final {
        return {};
    }

    /**
     * @brief Ignores the callback, as no device can arrive.
     */
    void set_device_arrived_callback(std::function<void()> /*callback*/) final {}

    // The identity must match libscale::UsbScaleDevice: users are mapped to the stored device by
    // this key, and a sync attempt registers an unknown key as a new device.

    /**
     * @brief Gets the driver key of the USB scale this replaces.
     * @return The hardware key string.
     */
    [[nodiscard]] auto get_device_key() const -> std::string_view final {
        return "usb:222d:0001";
    }

    /**
     * @brief Gets the name of the USB scale this replaces.
     * @return The device name.
     */
    [[nodiscard]] auto get_device_name() const -> std::string_view final {
        return "Soehnle Comfort Select";
    }

    /**
     * @brief Gets the impedance pathway of the USB scale this replaces.
     * @return The impedance pathway enum.
     */
    [[nodiscard]] auto get_impedance_pathway() const -> libscale::ImpedancePathway final {
        return libscale::ImpedancePathway::FootToFoot;
    }
};

}  // namespace comfort_select
