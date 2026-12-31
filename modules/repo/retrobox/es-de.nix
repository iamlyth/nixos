{
  lib,
  stdenv,
  fetchFromGitLab,
  fetchurl,
  fetchzip,
  cmake,
  gettext,
  pkg-config,
  alsa-lib,
  bluez,
  curl,
  ffmpeg_8,
  freetype,
  harfbuzz,
  icu,
  libGL,
  libgit2,
  libjpeg,
  libpng,
  libwebp,
  poppler,
  pugixml,
  SDL2,
  zlib
}:
let
  # nixpkgs removed the unmaintained FreeImage. Debian's FreeImageRe source
  # includes the pinned Yato headers; use system codecs, not CMake downloads.
  pool = "https://deb.debian.org/debian/pool/main/f/freeimage";
  debian = fetchzip {
    urls = [
      "${pool}/freeimage_4.2.1+ds-2.debian.tar.xz"
      "https://snapshot.debian.org/file/1318e449452528b51872348a592b4c20b885dfaa"
    ];
    hash = "sha256-moq/K0IfYALAB6YW8zMy4LEflaGIqQDB8hdvMSxu0Pc=";
  };
  freeimage = stdenv.mkDerivation {
    pname = "freeimagere";
    version = "4.2.1";
    src = fetchurl {
      urls = [
        "${pool}/freeimage_4.2.1+ds.orig.tar.xz"
        "https://snapshot.debian.org/file/4ae20a22185c1271148e0b41b5f9c7ec0f24fc39"
      ];
      hash = "sha256-v7Mwm9BgHUOKzo/kgxh9+nerEyOJtuBVxjycZXpcmKY=";
    };
    patches = map (name: "${debian}/patches/${name}.patch") [
      "fix-libwebpmux-linking"
      "restore-default-color-order"
      "vendor-yato"
      "set-soname"
      "drop-private-jversion-include"
      "yato-portable-arch-detection"
    ];
    nativeBuildInputs = [ cmake pkg-config ];
    buildInputs = [ libjpeg libpng libwebp zlib ];
    cmakeFlags = [
      "-DFREEIMAGE_COLORORDER=BGR"
      "-DUSE_SYSTEM_ZLIB=ON"
      "-DUSE_SYSTEM_LIBJPEG=ON"
      "-DUSE_SYSTEM_LIBPNG=ON"
      "-DUSE_SYSTEM_LIBWEBP=ON"
      "-DFREEIMAGE_WITH_LIBJPEG_TRANSFORMS=OFF"
      "-DFREEIMAGE_WITH_LIBOPENJPEG=OFF"
      "-DFREEIMAGE_WITH_LIBOPENEXR=OFF"
      "-DFREEIMAGE_WITH_LIBTIFF=OFF"
      "-DFREEIMAGE_WITH_LIBRAW=OFF"
      "-DFREEIMAGE_WITH_LIBHEIF=OFF"
      "-DFREEIMAGE_WITH_LIBJPEGXL=OFF"
      "-DFREEIMAGE_WITH_LIBJXR=OFF"
    ];
  };
in
# nixpkgs.es-de wraps the upstream AppImage, so build the fork from source.
stdenv.mkDerivation {
  pname = "es-de-romm";
  version = "3.5.0-unstable-2026-11-14";
  src = fetchFromGitLab {
    owner = "edoren";
    repo = "emulationstation-de";
    rev = "1434d5785182cfe3a658131f9b460ff9f9f15cd6";
    hash = "sha256-81HpTMCxQoToICVPdZ/OiaIvxVs4ljJFa6H/wQqBH1o=";
  };

  nativeBuildInputs = [ cmake gettext pkg-config ];
  buildInputs = [
    alsa-lib
    bluez
    curl
    ffmpeg_8
    freeimage
    freetype
    harfbuzz
    icu
    libGL
    libgit2
    poppler
    pugixml
    SDL2
  ];

  patches = [ ./romm.patch ./save-sync.patch ./native.patch ./arcade.patch ];
  postPatch = ''
    cp ${./NativeSave.h} es-app/src/RomM/SaveSync/NativeSave.h
    cp ${./Retrobox.h} es-app/src/RomM/SaveSync/Retrobox.h
    # FindFFmpeg uses pkg_check_modules without first loading FindPkgConfig.
    substituteInPlace CMake/Packages/FindFFmpeg.cmake \
      --replace-fail '# Locate FFmpeg' 'find_package(PkgConfig REQUIRED)'

    # FreeImageRe replaced Win32-style types and renamed the pixel fields.
    substituteInPlace es-core/src/ImageIO.cpp es-app/src/scrapers/Scraper.cpp \
      --replace-fail DWORD uint32_t
    substituteInPlace es-core/src/ImageIO.cpp es-core/src/components/GIFAnimComponent.cpp \
      es-app/src/MiximageGenerator.cpp es-app/src/scrapers/Scraper.cpp \
      --replace-fail BYTE uint8_t
    substituteInPlace es-app/src/scrapers/Scraper.cpp \
      --replace-fail RGBQUAD FIRGBA8 \
      --replace-fail .rgbBlue .blue \
      --replace-fail .rgbGreen .green \
      --replace-fail .rgbRed .red
  '';

  # The desktop target links the fork's vendored Argosy Sigil directly.
  cmakeFlags = [
    "-DRETRODECK=OFF"
    "-DAPPLICATION_UPDATER=OFF"
    "-DFFMPEG_ROOT=${lib.getDev ffmpeg_8}"
  ];

  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    test -x "$out/bin/es-de"
    test -d "$out/share/es-de/resources"
    "$out/bin/es-de" --version | grep -F 'ES-DE 3.5.0'
    runHook postInstallCheck
  '';

  meta = {
    description = "Standalone ES-DE frontend with RomM and Argosy Sigil integration";
    homepage = "https://gitlab.com/edoren/emulationstation-de";
    license = with lib.licenses; [ mit mpl20 ];
    mainProgram = "es-de";
    platforms = [ "x86_64-linux" ];
  };
}
