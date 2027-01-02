{ lib, fetchFromGitHub, cmake, python3Packages }:

python3Packages.buildPythonPackage {
  pname = "argosy-sigil";
  version = "2.3.0";
  pyproject = true;

  src = fetchFromGitHub {
    owner = "rommapp";
    repo = "argosy-sigil";
    rev = "d42e091d65ded2c88bb6616806464d164093b9eb";
    fetchSubmodules = true;
    hash = "sha256-VvQj3KHUexVtHPRsaDxFLy7QPCuYhdf/u9I2/NvmkAw=";
  };

  nativeBuildInputs = [ cmake ];
  build-system = with python3Packages; [ setuptools cffi ];
  dependencies = [ python3Packages.cffi ];

  # The binding's make target builds the static libraries that CFFI links.
  dontUseCmakeConfigure = true;
  preBuild = ''
    cd bindings/python
    CMAKE_BUILD_PARALLEL_LEVEL="$NIX_BUILD_CORES" make lib
  '';

  pythonImportsCheck = [ "sigil" ];
  nativeCheckInputs = [ python3Packages.pytestCheckHook ];
  # Test the installed extension, not the unbuilt sigil/ in the source tree.
  env.PYTHONSAFEPATH = "1";
  pytestFlags = [ "--import-mode=append" "test_sigil.py" "test_content_hash.py" ];

  meta = {
    homepage = "https://github.com/rommapp/argosy-sigil";
    license = lib.licenses.mpl20;
    platforms = [ "x86_64-linux" ];
  };
}
