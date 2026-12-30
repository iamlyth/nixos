// SPDX-License-Identifier: MIT
#pragma once
#include "RomMSaveProvider.h"
#include "utils/MathUtil.h"
#include <cerrno>
#include <cstdlib>
#include <ctime>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#include <filesystem>
#include <fstream>
#include <sys/stat.h>

// A native title has one portable save bundle. ES-DE owns the network and
// pairing; the child process owns the unpacked view only while a game runs.
class NativeSave final : public RomMSaveProvider {
    using Path = std::filesystem::path;
    Path dir, file;
    std::string system, id;
    bool valid(const Path& p) const {
        // Reuse the exact decoder that opens the save, before replacing a
        // local file or telling RomM that a transfer succeeded. No shell.
        const char* bundle = std::getenv("RETROBOX_BUNDLE");
        if (!bundle) return false;
        std::string exe = std::string(bundle) + "/bin/retrobox-native";
        std::string flag = "--verify", platform = system, game = id, path = p.string();
        char* args[] {exe.data(), flag.data(), platform.data(), game.data(), path.data(), nullptr};
        pid_t child;
        if (posix_spawn(&child, exe.c_str(), nullptr, nullptr, args, environ) != 0) return false;
        int status;
        while (waitpid(child, &status, 0) < 0) {
            if (errno != EINTR) return false;
        }
        return WIFEXITED(status) && WEXITSTATUS(status) == 0;
    }
    bool pending() const {
        namespace fs = std::filesystem;
        return fs::exists(fs::symlink_status(dir / "pending")) ||
            (system == "xbox" && fs::exists(fs::symlink_status(dir / "local/xbox.raw")));
    }
public:
    NativeSave(const Path& home, const std::string& platform, const std::string& romId)
        : dir(home / "native" / platform / romId), file(dir / "current.sav"),
          system(platform), id(romId) {}
    std::string getEmulatorName() const override { return "retrobox-" + system + "-v1"; }
    std::string getSlot() const override { return "retrobox-v1"; }
    bool readLocalSave(LocalSave& save, std::string& error) override {
        namespace fs = std::filesystem;
        save = LocalSave();
        save.fileName = getEmulatorName() + "-" + id + ".sav";
        if (pending()) {
            error = "Retrobox has an unfinished local save. Recover it before syncing.";
            return false;
        }
        if (!fs::exists(fs::symlink_status(file))) return true;
        struct stat st {};
        std::tm tm {};
        char when[32] {};
        if (!valid(file) || ::stat(file.c_str(), &st) != 0 || !gmtime_r(&st.st_mtime, &tm) ||
            !std::strftime(when, sizeof(when), "%Y-%m-%dT%H:%M:%SZ", &tm)) {
            error = "Cannot read this Retrobox save";
            return false;
        }
        save.exists = true;
        save.updatedAt = when;
        save.sizeBytes = st.st_size;
        save.contentHash = Utils::Math::md5Hash(file.string(), true);
        if (save.contentHash.empty()) error = "Cannot check Retrobox save";
        return !save.contentHash.empty();
    }
    std::string getUploadFile() override { return file.string(); }
    bool installDownload(const std::string& incoming) override {
        namespace fs = std::filesystem;
        if (pending()) return false;
        fs::create_directories(dir);
        // The download cache may be on another filesystem. Verify the staged copy.
        const Path staged = dir / "incoming.tmp";
        fs::remove(staged);
        fs::copy_file(incoming, staged);
        if (!valid(staged)) {
            fs::remove(staged);
            return false;
        }
        if (fs::exists(fs::symlink_status(file))) {
            if (!valid(file)) return false;
            fs::remove(dir / "previous.tmp");
            fs::copy_file(file, dir / "previous.tmp");
            fs::rename(dir / "previous.tmp", dir / "previous.sav");
        }
        fs::rename(staged, file);
        return true;
    }
    bool setAsideLocalSave() override {
        if (pending() || !valid(file)) return false;
        std::filesystem::rename(file, dir / "removed.sav");
        return true;
    }
};
