"""Odysseus Companion: the exact files of the picture model and of the program that runs it.

This is the set that was tested on the laptop on 2026-12-23: Python 3.13 with PyTorch for
Windows on ARM, and FLUX.2 klein 4B of Black Forest Labs (Apache 2.0). Each line has a
file, its size and its SHA-256, so nothing else than what was tested can come in.
"""

import hashlib

PYTHON = (
    "https://releases.astral.sh/github/python-build-standalone/releases/download/20261215/"
    "cpython-3.13.18%2B20261215-aarch64-pc-windows-msvc-install_only_stripped.tar.gz",
    "5c4f730b340221d5513ca9f6490d85e987b7ea295287534bd03a5b4712e0b6db",
)
# PyPI has no PyTorch for this laptop. This is the build of NVIDIA itself.
NVIDIA = "https://pypi.nvidia.com/nvtorch_oot/"
NVIDIA_FILES = (
    (
        "torch/torch-2.16.0%2Bcu135-cp313-cp313-win_arm64.whl",
        842564138,
        "9479b631d6f21c4dd1c1bf6f65953cf695413cf937a57fe6f4f429b51614bf6f",
    ),
    (
        "torchvision/torchvision-0.29.2%2Bcu135-py3-none-win_arm64.whl",
        6355876,
        "2f50a97ea0035b1ee849dd30b891aa0d91761cfe81936bf30ccd5003853c70f8",
    ),
)
PYPI = "https://files.pythonhosted.org/packages/"
PYPI_FILES = (
    ("29/8e/d77aa769cf76472ede10e73e5c27ed22587ff12091fdd7408bc390f41af7/accelerate-1.16.0-py3-none-any.whl", 389390, "180885b6d7b05a19dc2dd6f722c5ce930f615e81e9e5f79d3ca910ddb9e6859e"),
    ("5e/b1/9530d6bee606979d54501adcc767d958a38929827f11a524b0d93429d2ad/annotated_doc-0.0.7-py3-none-any.whl", 5286, "6bc31bbbec6dfaaedc1676dbc11dbda96fe22a2b5c400e9ebad113fec44a9dc6"),
    ("99/91/8acff4f5e50511b911bbccb72b8628a49c68ce14148cd9f6431094859a90/annotated_types-0.8.0-py3-none-any.whl", 13427, "f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0"),
    ("a9/16/7757fb84c819accc7d7e9af5291b261e4abb8627ee040f99e7d35ef2457a/anyio-4.16.0-py3-none-any.whl", 134521, "c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026"),
    ("6d/39/5eec3296860b94ac20bb8ed807725b88f6adfab3f343df592afd975f5f86/certifi-2026.11.20-py3-none-any.whl", 127913, "7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f"),
    ("b4/02/9c2209835e8767fefe1d91c22ae700bee5e6105e0e820debdf3e4fd07e86/charset_normalizer-3.5.3-cp313-cp313-win_arm64.whl", 200777, "8b969f0309de905101bc3d2471c112e9ccbba711a7590b12d51f372b4163688a"),
    ("31/7d/164b7ffc8624fe9efb4221bf9af485d5c1e41b9ae118045d2b6dc5457d8b/click-8.5.1-py3-none-any.whl", 126163, "8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37"),
    ("d1/d6/3965ed04c63042e047cb6a3e6ed1a63a35087b6a609aa3a15ed8ac56c221/colorama-0.4.6-py2.py3-none-any.whl", 25335, "4f1d9991f5acc0ca119f9d443620b77f9d6b33703e51011c16baf57afb285fc6"),
    ("57/a1/f429c98a636585afdbfdbcc54b60572b5f355326e2e4d4137640d4fa8bb3/cuda_pathfinder-1.10.2-py3-none-any.whl", 65121, "8852df4715c81592b3eda8aa51dc5c1303116507eda5f4e0250305628ae8c8af"),
    ("e6/4a/7d75cd156b6651831473a60f5a4dfa96b5b6f1d04ccb47fcac1f8a08456e/cuda_toolkit-13.5.0-py2.py3-none-any.whl", 2706, "d5b168b8284af2bad07f313b4d9fd5af0d1c7d6a26b7b019f735784ef718a737"),
    ("6f/11/c07b85f2de44a3b554531e8f6d227082faf4cbd2715b0d35fbe64ae202be/diffusers-0.43.0-py3-none-any.whl", 6518637, "8afb8ff1b09d693854de0412d8bdc94fc9e6e6e4efefb2386c616f64a4dc9ac6"),
    ("98/67/9a25620cfe8714d1cbc824dfa137726f51c3f96907d03481d59dc4b9a826/filelock-4.7.0-py3-none-any.whl", 250968, "4683ff145006a0a568ae9ebcacedab5b7c36974ff1852beb8d24eb543b68769b"),
    ("6c/c0/a98505f18594f1bce828bb159cec0fcf9860562f1a2c85913409fc8f3d9e/fsspec-2026.9.0-py3-none-any.whl", 221738, "8dd6e646e99ea382bd85f97a45e6b526a442d79423a7dc673f1e2756d05fcb5f"),
    ("04/4b/29cac41a4d98d144bf5f6d33995617b185d14b22401f75ca86f384e87ff1/h11-0.16.0-py3-none-any.whl", 37515, "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86"),
    ("33/e6/e19427af0bb1ede1f4062c4a30868b97ef754228063d6c64a1bfaccd89af/hf_xet-1.8.2-cp38-abi3-win_arm64.whl", 3981098, "f0fda47ce4f11d968dfa6a89656fd46ca49309177578964136b32df517673219"),
    ("3a/99/f09b0debe5548a1c72bda118309d664b281d463670d7afc54094e21784ab/httpcore2-2.18.1-py3-none-any.whl", 87299, "7efa2a2bb6ee1c499859276252e65083b7ac434f9781a96c9a6d7178b9eec252"),
    ("ec/bc/be583006efe6a5bd50d64d3bbbea90d2bd42a5541868eda4d13359e17d18/httpx2-2.18.1-py3-none-any.whl", 99428, "72412b3d2491b60287ed0d261b197e3b1b884212a2054925cc486a8f3d878372"),
    ("3f/46/7eaf352186f0255785a32016ea418f1f8a835b660a91c2cf14af70474ed5/huggingface_hub-2.8.0-py3-none-any.whl", 874943, "e70940e7dda7b2c49d5bfe521d380501322ba9b96c33745318ffd902793c5ad6"),
    ("30/a7/caf58945e4b58d65a2e1600a58874c054186ed409c4ea39de423a0862dcb/idna-3.22-py3-none-any.whl", 70668, "31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4"),
    ("7f/61/0c0fae37eb561d8fddb788cbae0f227051628d70d67498a8a116c1f547d7/importlib_metadata-10.2.0-py3-none-any.whl", 34109, "c7a4bf1c7479601f6b8e437cfc14f4f77028ba62a8f34ae95cd93d9774dfba51"),
    ("62/a1/3d680cbfd5f4b8f15abc1d571870c5fc3e594bb582bc3b64ea099db13e56/jinja2-3.1.6-py3-none-any.whl", 134899, "85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67"),
    ("f2/bd/cb3a6e7dd53a3bfa6d3a100e15ff51439db45de0e33cb320d413753f88c8/kernels-0.19.3-cp310-abi3-win_arm64.whl", 2553240, "8c58d28eb66ae10a48e86e388199a87747ef3653d70c24c9d032f28bf796560b"),
    ("0a/28/7ded071d0975dcc6d5d106ffbf7b3ca420f7caa3b8a235fa604b6e37032a/lazy_importer-0.1.0-py3-none-any.whl", 12580, "bd93fab7bef18e842eea02b839410954d37889140dc64ca4d9680aec6880c739"),
    ("18/9e/fe8e0e95757f448e97099819bdfcd0efeea28b85abb4944c13fa9165fe16/markdown_it_py-4.4.0-py3-none-any.whl", 100181, "54aabf22be5c222fb6267aa11bed4c616658c7cee1ba0dc9bd87a1e3258395ad"),
    ("9f/a8/9b662783ffaa1149221432a923cee562f78b9cbbb8baa3df9b3753e63e1e/markupsafe-3.0.4-cp313-cp313-win_arm64.whl", 14189, "06de8ef6331f6e822c28d577dc8bf43fe398800477c49498f38fc38b67ff33fc"),
    ("b3/38/89ba8ad64ae25be8de66a6d463314cf1eb366222074cfda9ee839c56a4b4/mdurl-0.1.2-py3-none-any.whl", 9979, "84008a41e51615a49fc9966191ff91509e3c40b939176e643fd50a5c2196b8f8"),
    ("43/e3/7d92a15f894aa0c9c4b49b8ee9ac9850d6e63b03c9c32c0367a13ae62209/mpmath-1.3.0-py3-none-any.whl", 536198, "a0b2b9fe80bbcd81a6647ff13108738cfb482d481d826cc0e02f5b35e5c88d2c"),
    ("7e/cd/fe58041e9011f307c490e3e17dd48cc516448f7c698a3f2d9d9d65d7e6a8/networkx-3.7-py3-none-any.whl", 2142205, "e3fd2c13a7814cee3746340d8d7f8598a67f16a58bf47fb7f8793fab6efca1b0"),
    ("ac/b0/792631d03588912e948c1249c03a78ca9af0c548670f8fd63ea014cbc14a/numpy-2.5.5-cp313-cp313-win_arm64.whl", 10528296, "e0b87886bb45621d9279dad4ab9f2d154b5db0b019d378c107b8f71527b06a4a"),
    ("4d/89/c875dcd88abc508a98a725214a30b2c001406095855154f32ee3f0946409/nvidia_cublas-13.10.0.20-py3-none-win_arm64.whl", 279793527, "05929d6a64af9edce1951ff82a514d630fc1a2369bcfe1ab195f5e85266dbfed"),
    ("5d/90/12f34adbd68315a849bb5781abc4248126891ad3500e0af33feda78bfa02/nvidia_cuda_cupti-13.5.25-py3-none-win_arm64.whl", 8369089, "1009ccac283f1c2ac487ef35922ce35d4f83112429f3a2f74697e9893f78fb5d"),
    ("d9/62/b858b2e6da4d9f4ab2744dcd337dc31c75bc4db4ad35543a04ee07bb3eab/nvidia_cuda_nvrtc-13.5.37-py3-none-win_arm64.whl", 45119472, "d47388d9054a9f16c705d86e59d7e6c57e85beece36d23d1657833531fa913aa"),
    ("8f/35/dbd62813d7cdc3a958bec65b846e8bb3ff41e7af461802f7c0e2a522d7b2/nvidia_cuda_runtime-13.5.37-py3-none-win_arm64.whl", 2779932, "dcbcb895bc2098b4a6784b12b0a1ceafb09359dc95f4f92ea688ac935a106877"),
    ("de/d9/54af2f4d84ce20ff563851ecb27ea36eadc911f7b9b6f624c4f9f05eb67c/nvidia_cudnn_cu13-9.28.1.4-py3-none-win_arm64.whl", 258520920, "2ad4c2092cc6c2069986898a2758f5501a2ad77ba6142f7c236fb8d765a6d6cf"),
    ("9c/78/ec6cff1d3ba1d743acd7d6889db148fa00b97038bce8b169e49edb7c5a1b/nvidia_cufft-12.5.0.14-py3-none-win_arm64.whl", 165385033, "77eaacecf83758e8e20458a199d56359d46596e3a2814af741f27d1f483381e9"),
    ("c7/1c/4806430849d745b8133481fe9c6ac0d47d2ca5c54f2ae34c4f64b7cb7032/nvidia_curand-10.4.5.25-py3-none-win_arm64.whl", 77108234, "c998546b8bd1c746f2872cc11ec4c79b006dfed2a5b0acd25e7b710522b2d7f4"),
    ("c4/f9/733a3c7876db2f8fb154315cd4832fcbd2e6acd74f9274521444416388a8/nvidia_cusolver-12.4.1.2-py3-none-win_arm64.whl", 103368508, "8ec8a68b661ecdb89f4724a993ea9fab5c8096fc14aee5452344628a11529715"),
    ("a9/4d/18ba5c89b1968c8af804b33f647b2d94307c6fa98591a84d985f7b657b12/nvidia_cusparse-12.9.4.2-py3-none-win_arm64.whl", 228043702, "50d7a8c47c377c44ec1db681710156a28246ddfe3bde7be801daa85aba5483cc"),
    ("9e/35/65a0a2bca25b4bc261d1a21b9212aa533dcb9a206b937b82fbb0ebf042f4/nvidia_nvjitlink-13.5.79-py3-none-win_arm64.whl", 38552753, "a534ef0c7cc0fc58f682468b30e18ee4b2f91a42df1fd7d10f317df6621a9d63"),
    ("0b/67/009876c29ca58392ccab9b93740d362e8c67a5bc8e0d904b760d4c4677c2/nvidia_nvtx-13.5.25-py3-none-win_arm64.whl", 197290, "5ac04b5c42fc4304e799c597afd6306d4636a6445f7bfcdac07ef2435f77b6a5"),
    ("ba/7b/5504f91c9c2733f693d7759e50ede5d27119d4da7e5836c46d3b5ff81d56/packaging-26.4-py3-none-any.whl", 140049, "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2"),
    ("87/7d/8d02eba9f7ecc87f8e90f731e032cc4773802f2a843763afd0c66a535ff4/pillow-13.0.0-cp313-cp313-win_arm64.whl", 2698826, "40a266371ece581e5de13b6635ef78d7487824af80561b6ca27694a88c19bc0f"),
    ("8c/c7/7bb2e321574b10df20cbde462a94e2b71d05f9bbda251ef27d104668306a/psutil-7.2.2-cp37-abi3-win_arm64.whl", 134617, "8c233660f575a5a89e6d4cb65d9f938126312bca76d8fe087b947b3a1aaac9ee"),
    ("8a/8c/824a686c4ba815ddb0722f9e66272088bccd4e1ae1d2f7015375e4a4fc7f/pydantic-2.14.4-py3-none-any.whl", 494865, "653a2ad9f6d8858529c77c72717d0ea991d6c6837fe683246b2f4b2bbfc3fadc"),
    ("c7/18/b4491f24c42f6d31b149d30c2b1bb5a062e3a79ee626cc0aa2161e86eb5a/pydantic_core-2.50.5-cp313-cp313-win_arm64.whl", 2172693, "cbec4aad328be58961c738b83fc2c7bd993242d2366f949d914e8c09266dee0e"),
    ("1e/69/7571ad1e4f4bc84a53d917d18e4cf0b75c2c71b2ee5baeb44637a91c47f6/pygments-2.21.1-py3-none-any.whl", 1256096, "25abec17e464ad42ce80606a0f2f9d9097c59868e168ec41f28620c1d74f15e6"),
    ("6c/54/0b5ff5c74dba3d79a93d78d941282008c6a0ace650e6fc3ebb6d91df349f/pyyaml-6.0.5-cp313-cp313-win_arm64.whl", 147522, "c9fdb09796dcf62f6f23a501abdb1a2b97d8ae5a4896b08b08b14a0452c900a0"),
    ("b1/0b/9a01e455c707c08232c5b49729a20acffcc3b39e98da3470708e4cba8ced/regex-2026.12.19-cp313-cp313-win_arm64.whl", 286233, "3edb49c7fa9c6de7da904e47d32ebf0d0707f5aa31b2549f23e4331e040765a5"),
    ("a0/f4/c67b0b3f1b9245e8d266f0f112c500d50e5b4e83cb6f3b71b6528104182a/requests-2.34.2-py3-none-any.whl", 73075, "2a0d60c172f83ac6ab31e4554906c0f3b3588d37b5cb939b1c061f4907e278e0"),
    ("82/3b/64d4899d73f91ba49a8c18a8ff3f0ea8f1c1d75481760df8c68ef5235bf5/rich-15.0.0-py3-none-any.whl", 310654, "33bd4ef74232fb73fe9279a257718407f169c09b78a87ad3d296f548e27de0bb"),
    ("8d/fc/7eedc3510d97878876e32774eebbeb61c43f148a96e915c84229a3e967aa/safetensors-0.8.0-cp310-abi3-win_arm64.whl", 340500, "f7838e5135a406ad3e02efdcb8cf2e5397d368b0154537c4fec682dbc544d452"),
    ("ef/55/6dc6d6bb953bdfc52519a0059592c52b6e3b8ad51cf8256dffceb55b0610/setuptools-84.2.1-py3-none-any.whl", 876263, "ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2"),
    ("e0/f9/0595336914c5619e5f28a1fb793285925a8cd4b432c9da0a987836c7f822/shellingham-1.5.4-py2.py3-none-any.whl", 9755, "7ecfff8f2fd72616f7481040475a65b2bf8af90a56c89140852d1120324e8686"),
    ("a2/09/77d55d46fd61b4a135c444fc97158ef34a095e5681d0a6c10b75bf356191/sympy-1.14.0-py3-none-any.whl", 6299353, "e091cc3e99d2141a0ba2847328f5479b05d94a6635cb96148ccb3f34671bd8f5"),
    ("53/77/a476b6f73a661c11d113a342d2326b91506cf2285f0995d1212a6bb2022d/tokenizers-0.23.3-cp310-abi3-win_arm64.whl", 2742580, "7e48734d2de9260d86f03ab056d2cfeeff3869f61dbd49aaa15a2793b5f3458b"),
    ("c3/49/6b0a22e69c844c0b18cb66c206bdd791693d0cf845badc5f84e6448f2192/tomlkit-0.15.3-py3-none-any.whl", 55467, "a83ce6de3b648e68dd9b50aabadad749ba823eb58b1d026f3c0a283c4767a9c1"),
    ("62/3b/1be88874b4a3ba59026e1eb28bf3a1e9b56641162e86cbfd38baeb3282d9/tqdm-4.70.2-py3-none-any.whl", 80326, "5420da0446299e28e4ffacbf567e78f76c304202c830ce2d8333284137ec592e"),
    ("07/b3/ddfec4c96dec0665e71b5d3df9137959e934888d392fa491532b90e8ba12/transformers-5.27.1-py3-none-any.whl", 14024846, "fa82934c056b7cbec8f5db14b2a9ed6ea80ca9e61594f35e434ce208ed5f3ca8"),
    ("51/e9/3a7820be2bb0fe53b6bc9c3be26d3d1158004e4c3ab953aa6840b955b1e9/truststore-0.10.5-py3-none-any.whl", 19017, "9aaaedaefaf06d8b206278cf8b5012bc897f485a874503501e12d776df78951c"),
    ("0b/83/931bcfca2b987c78713060d24dcd017f39584588d0a6e0caafff037a4089/typer-0.29.5-py3-none-any.whl", 124255, "4faa8363dddaf3637e17aa3c172ae6d8e036da07cf8956d405e9acaff78d737b"),
    ("49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl", 45571, "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8"),
    ("de/0c/ea2544850a7c135e15033a5c7a8e7211136184b7ae63e2239d557c2b3019/typing_inspection-0.4.5-py3-none-any.whl", 14874, "bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39"),
    ("2a/6c/4df62db7d535c9b55abf7dfc92f86f15234eb82f7f45ce9ffc2be9f70743/urllib3-2.8.1-py3-none-any.whl", 137362, "12e17a1ecf5a4b92c85b50e43c624b039033bf0ffadb98f77cd8e53fa57b0435"),
    ("b8/44/7bd2007260da11cccca29ba2d4c345f1287aa663db38ee7cefeabf6386a5/zipp-4.1.2-py3-none-any.whl", 10581, "b30cb6cd253122169c47de245ca24a86bac2a5d3802ba15bf7ba6414eb9e144d"),
)
MODEL = "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B/resolve/"
REVISION = "e7b7dc27f91deacad38e78976d1f2b499d76a294"
MODEL_FILES = (
    ("LICENSE.md", 9584, "ca02bc51900ab07789d1b70283329e7137f5af98f5161c23a1c81fc38a4af1fe"),
    ("model_index.json", 446, "51a76cb1cf3ed37423a1128c79c22faee8e6fbe7f5aaeb737f0a258930dbaac0"),
    ("scheduler/scheduler_config.json", 486, "067afb012cef64553a763447d1efd93daeffcc0123ca7e25b09f8de20b90762e"),
    ("text_encoder/config.json", 1536, "214b4c29a0d975e9fddf9994a5673f22cb2c4c5750352f9227c2c3251ebeab40"),
    ("text_encoder/generation_config.json", 214, "4347b1aeed2b2b78bc059920a0b7f5fec71482e1344952b76d7665d638d71f13"),
    ("text_encoder/model-00001-of-00002.safetensors", 4967215360, "8c0506e7f4936fa7e26183a4fd8da4e2bdbc5990ba64ae441f965d51228f36ea"),
    ("text_encoder/model-00002-of-00002.safetensors", 3077766632, "82f2bd839378541b0557bfabaf37c7d3d637071fdcb73302dedd7cf61162ce07"),
    ("text_encoder/model.safetensors.index.json", 32855, "06b3d5319b6d76d1a4a2433419180016cfd54ed62d086a5e6567a809f8c82634"),
    ("tokenizer/added_tokens.json", 707, "c0284b582e14987fbd3d5a2cb2bd139084371ed9acbae488829a1c900833c680"),
    ("tokenizer/chat_template.jinja", 4168, "a55ee1b1660128b7098723e0abcd92caa0788061051c62d51cbe87d9cf1974d8"),
    ("tokenizer/merges.txt", 1671853, "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"),
    ("tokenizer/special_tokens_map.json", 613, "76862e765266b85aa9459767e33cbaf13970f327a0e88d1c65846c2ddd3a1ecd"),
    ("tokenizer/tokenizer.json", 11422654, "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4"),
    ("tokenizer/tokenizer_config.json", 5404, "443bfa629eb16387a12edbf92a76f6a6f10b2af3b53d87ba1550adfcf45f7fa0"),
    ("tokenizer/vocab.json", 2776833, "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"),
    ("transformer/config.json", 541, "09733c74a3da6d17dd0a0472a091a8950c7c6935889c32c16cc800ede05029de"),
    ("transformer/diffusion_pytorch_model.safetensors", 7751109744, "9f29f9edcfdae452a653ffb51a534ca4decd389952c225724ff3b94042612a6e"),
    ("vae/config.json", 821, "0d6dfb69ae95a5e2ac9836284bbb63d8b38ce67b25ba2dff380752b2a10ab948"),
    ("vae/diffusion_pytorch_model.safetensors", 168120878, "ca70d2202afe6415bdbcb8793ba8cd99fd159cfe6192381504d6c4d3036e0f04"),
)
PROGRAM = hashlib.sha256(repr((PYTHON, NVIDIA_FILES, PYPI_FILES)).encode()).hexdigest()[:12]


def listed(base, files, whole_path=False):
    return [
        {
            "name": path if whole_path else path.rpartition("/")[2].replace("%2B", "+"),
            "url": base + path,
            "size": size,
            "sha256": checksum,
        }
        for path, size, checksum in files
    ]


def program_files():
    return listed(NVIDIA, NVIDIA_FILES) + listed(PYPI, PYPI_FILES)


def model_files():
    return listed(f"{MODEL}{REVISION}/", MODEL_FILES, whole_path=True)
