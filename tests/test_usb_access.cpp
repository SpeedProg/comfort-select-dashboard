#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <string>

#include "gui/usb_access.hpp"

#ifdef __linux__
#include <unistd.h>
#endif

using comfort_select::check_usb_access;
using comfort_select::UsbAccess;

namespace {
constexpr int scale_number = 7;

// A directory that looks like the parts of a Linux system that describe USB devices.
class UsbAccessTest : public ::testing::Test {
   protected:
    void SetUp() override {
        auto const* const info = ::testing::UnitTest::GetInstance()->current_test_info();
        m_root =
            std::filesystem::temp_directory_path() / (std::string("usb_access_") + info->name());
        std::filesystem::remove_all(m_root);
        std::filesystem::create_directories(m_root / "sys/bus/usb/devices/usb1");
        std::filesystem::create_directories(m_root / "dev/bus/usb/001");
        add_device("1-1", "1d6b", 2);
    }

    void TearDown() override {
        std::filesystem::remove_all(m_root);
    }

    void add_device(const std::string& name, const std::string& vendor, int number) const {
        auto const device = m_root / "sys/bus/usb/devices" / name;
        std::filesystem::create_directories(device);
        std::ofstream(device / "idVendor") << vendor << '\n';
        std::ofstream(device / "idProduct") << "0001\n";
        std::ofstream(device / "busnum") << "1\n";
        std::ofstream(device / "devnum") << number << '\n';
    }

    void add_device_file(std::filesystem::perms permissions) const {
        auto const node = m_root / "dev/bus/usb/001/007";
        std::ofstream(node) << "scale";
        std::filesystem::permissions(node, permissions);
    }

    [[nodiscard]] auto root() const -> const std::filesystem::path& {
        return m_root;
    }

   private:
    std::filesystem::path m_root;
};
}  // namespace

#ifdef __linux__
TEST_F(UsbAccessTest, ReportsMissingScale) {
    EXPECT_EQ(check_usb_access(root()), UsbAccess::NoDevice);
}

TEST_F(UsbAccessTest, ReportsUsableScale) {
    add_device("1-2", "222d", scale_number);
    add_device_file(std::filesystem::perms::owner_read | std::filesystem::perms::owner_write);
    EXPECT_EQ(check_usb_access(root()), UsbAccess::Granted);
}

TEST_F(UsbAccessTest, ReadOnlyScaleIsDenied) {
    if (geteuid() == 0) {
        GTEST_SKIP() << "root may open every file";
    }
    add_device("1-2", "222d", scale_number);
    add_device_file(std::filesystem::perms::owner_read);
    EXPECT_EQ(check_usb_access(root()), UsbAccess::Denied);
}

TEST_F(UsbAccessTest, MissingDeviceFileIsUnknown) {
    add_device("1-2", "222d", scale_number);
    EXPECT_EQ(check_usb_access(root()), UsbAccess::Unknown);
}

TEST_F(UsbAccessTest, SystemWithoutUsbFilesIsUnknown) {
    EXPECT_EQ(check_usb_access(root() / "missing"), UsbAccess::Unknown);
}
#else
TEST_F(UsbAccessTest, IsUnknownOnOtherSystems) {
    EXPECT_EQ(check_usb_access(), UsbAccess::Unknown);
}
#endif
