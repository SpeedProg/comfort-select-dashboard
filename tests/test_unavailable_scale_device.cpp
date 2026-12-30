#include <gtest/gtest.h>

#include <exception>

#include "gui/unavailable_scale_device.hpp"
#include "libscale/device.hpp"

using comfort_select::UnavailableScaleDevice;

TEST(UnavailableScaleDeviceTest /*unused*/, NeverConnectsAndReadsNothing) {
    UnavailableScaleDevice device;

    EXPECT_FALSE(device.connect());
    EXPECT_FALSE(device.is_connected());
    EXPECT_TRUE(device.read_users().empty());
    EXPECT_TRUE(device.read_measurements("1").empty());
}

TEST(UnavailableScaleDeviceTest /*unused*/, SharesIdentityWithUsbScale) {
    UnavailableScaleDevice const device;

    try {
        libscale::UsbScaleDevice const usb_device;
        EXPECT_EQ(device.get_device_key(), usb_device.get_device_key());
        EXPECT_EQ(device.get_device_name(), usb_device.get_device_name());
        EXPECT_EQ(device.get_impedance_pathway(), usb_device.get_impedance_pathway());
    } catch (const std::exception& error) {
        GTEST_SKIP() << "USB is not available here: " << error.what();
    }
}
