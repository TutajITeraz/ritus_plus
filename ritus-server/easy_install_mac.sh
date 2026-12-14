#!/bin/bash

# Logfile
LOGFILE="install.log"
touch $LOGFILE

# Helper function to print and log messages
print_and_log() {
    echo -e "$1"
    echo -e "$1" >> $LOGFILE
}

# Function to run a command and log output (short log)
run_cmd() {
    print_and_log "Running: $1"
    eval "$1" >> $LOGFILE 2>&1
    if [[ $? -ne 0 ]]; then
        print_and_log "ERROR: Command '$1' failed. Check $LOGFILE for details."
        tail -n 20 $LOGFILE
        exit 1
    fi
}

print_and_log "Installation script started."

print_and_log "Installing Homebrew and python@3.11..."
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/master/install.sh)"

echo >> ~/.zprofile
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"

print_and_log "Installing python@3.11..."
run_cmd "brew install python@3.11"

print_and_log "Installing system dependencies (libpng, zlib)..."
run_cmd "brew install libpng zlib"

print_and_log "Creating and activating virtual environment (.venv) with Python 3.11..."
run_cmd "/opt/homebrew/opt/python@3.11/bin/python3.11 -m venv .venv"
source .venv/bin/activate

print_and_log "Verifying Python version in virtual environment..."
run_cmd ".venv/bin/python3.11 --version"

print_and_log "Ensuring python3 package manager is installed..."
run_cmd ".venv/bin/python3.11 -m ensurepip --upgrade"

print_and_log "Updating pip to the latest version..."
run_cmd ".venv/bin/pip install --upgrade pip --quiet"

print_and_log "Clearing pip cache..."
run_cmd ".venv/bin/pip cache purge"

#print_and_log "Uninstalling any existing packages to avoid conflicts..."
#run_cmd ".venv/bin/pip uninstall -y flask flask-cors kraken lightning lightning-utilities matplotlib numpy opencv-python pillow python-bidi pytorch-lightning scikit-image scipy shapely torch torchmetrics torchvision torchaudio backports.tarfile httpx openai flask-caching flask-migrate flask-sqlalchemy rapidfuzz || true"

# Pin versions compatible with kraken==7.3 (validated together in this
# repo's local dev venv: numpy 2.2.6, torch 2.14.0). Keep these updated
# together as a set - kraken's own metadata (`pip show kraken`) lists its
# exact required ranges if you need to bump further.
print_and_log "Installing numpy==2.2.6..."
run_cmd ".venv/bin/pip install numpy==2.2.6 --quiet"

print_and_log "Installing scikit-image==0.26.0..."
run_cmd ".venv/bin/pip install scikit-image==0.26.0 --quiet"

print_and_log "Installing scipy==1.16.3..."
run_cmd ".venv/bin/pip install scipy==1.16.3 --quiet"

print_and_log "Installing torchmetrics==1.4.3..."
run_cmd ".venv/bin/pip install torchmetrics==1.4.3 --quiet"

print_and_log "Installing lightning==2.6.6..."
run_cmd ".venv/bin/pip install lightning==2.6.6 --quiet"

print_and_log "Installing pytorch-lightning==2.6.6..."
run_cmd ".venv/bin/pip install pytorch-lightning==2.6.6 --quiet"


print_and_log "Installing python-bidi==0.6.7..."
run_cmd ".venv/bin/pip install python-bidi==0.6.7 --quiet"

print_and_log "Installing shapely==2.1.2..."
run_cmd ".venv/bin/pip install shapely==2.1.2 --quiet"

# kraken is installed with --no-deps so that no later step can move it to
# another version: that has happened twice (5.2.7 -> 6.0.3, then 6.0.3 ->
# 7.3, both pulled in by `pip install git+.../party.git`). Its dependencies
# are pinned explicitly above/below instead.
# kraken 7 is required: user fine-tuned models in models/custom/ are kraken 7
# safetensors files, which kraken 6 cannot read.
print_and_log "Installing kraken==7.3..."
run_cmd ".venv/bin/pip install kraken==7.3 --no-deps --quiet"

# Install kraken dependencies explicitly
print_and_log "Installing kraken dependencies..."
run_cmd ".venv/bin/pip install coremltools==9.0 jsonschema lxml packaging protobuf pyarrow regex requests rich==14.0.0 scikit-learn==1.7.2 threadpoolctl==3.6.0 jinja2==3.1.6 safetensors==0.7.0 htrmopo==0.6 iso639-lang platformdirs click==8.2.1 --quiet"

print_and_log "Installing flask..."
run_cmd ".venv/bin/pip install flask --quiet"

print_and_log "Installing flask-cors==6.0.0..."
run_cmd ".venv/bin/pip install flask-cors==6.0.0 --quiet"

print_and_log "Installing flask-migrate and flask-sqlalchemy..."
run_cmd ".venv/bin/pip install flask-migrate flask-sqlalchemy --quiet"

print_and_log "Installing pillow==10.4.0..."
run_cmd ".venv/bin/pip install pillow==10.4.0 --quiet"

print_and_log "Installing rapidfuzz..."
run_cmd ".venv/bin/pip install rapidfuzz --quiet"

print_and_log "Installing opencv-python==4.12.0.88..."
run_cmd ".venv/bin/pip install opencv-python==4.12.0.88 --quiet"

print_and_log "Installing matplotlib==3.9.4..."
run_cmd ".venv/bin/pip install matplotlib==3.9.4 --quiet"

print_and_log "Installing flask-caching..."
run_cmd ".venv/bin/pip install flask-caching --quiet"

print_and_log "Installing flask_jwt..."
run_cmd ".venv/bin/pip install flask_jwt --quiet"

print_and_log "Installing flask_jwt_extended ..."
run_cmd ".venv/bin/pip install flask_jwt_extended --quiet"

print_and_log "Installing pandas..."
run_cmd ".venv/bin/pip install pandas --quiet"

# Party (git+https://github.com/mittagessen/party.git) is no longer
# installed: the server does not use it, and its current main branch needs
# htrmopo~=0.3, which conflicts with kraken 7.3 (htrmopo~=0.6).

print_and_log "Installing transformers (TrOCR recognition models, e.g. TrOCR_Manicule_2026_Latin_Medieval)..."
# The TrOCR checkpoints are published in the transformers v5 layout
# (processor_config.json), which transformers 4.x cannot read - hence the
# >=5 floor. Without this package the server still starts and every kraken
# model works; only the TrOCR entries in the model dropdown fail.
# transformers 5.13+ needs safetensors>=0.8 and huggingface-hub 1.17+ needs
# click>=8.4; kraken 7.3 pins safetensors~=0.7 and click<8.3. Hence the pins.
run_cmd ".venv/bin/pip install transformers==5.12.0 'huggingface-hub>=1.5,<1.17' --quiet"

print_and_log "Installing optional dependencies (backports.tarfile, httpx, openai)..."
run_cmd ".venv/bin/pip install backports.tarfile httpx openai --force-reinstall --quiet"

print_and_log "Installing anthropic and cryptography (Claude transcription, encrypted API keys)..."
run_cmd ".venv/bin/pip install anthropic cryptography --quiet"

print_and_log "Reinstalling numpy==2.2.6 to ensure compatibility (the openai reinstall above can pull in a different numpy)..."
run_cmd ".venv/bin/pip install --force-reinstall numpy==2.2.6 --quiet"

# Check if user wants to install Torch for acceleration
read -p "Do you want to install PyTorch for GPU/CPU acceleration (this can take up to 10GB)? (y/n): " accel_choice

# kraken==7.3 requires torch>=2.9.0,<=2.14. torch==2.14.0/torchvision==0.29.2
# is what was validated with it. torchaudio is not used by the server and has
# no release for torch 2.10+, so it is not installed.
if [[ "$accel_choice" == "y" || "$accel_choice" == "Y" ]]; then
    if [[ "$(uname)" == "Darwin" ]]; then
        print_and_log "Installing torch==2.14.0 (MPS support on Apple Silicon)..."
        run_cmd ".venv/bin/pip install torch==2.14.0 torchvision==0.29.2 --quiet"
    else
        read -p "Do you have CUDA or ROCm installed? (y/n): " gpu_choice
        if [[ "$gpu_choice" == "y" || "$gpu_choice" == "Y" ]]; then
            print_and_log "Installing torch==2.14.0 with GPU support..."
            run_cmd ".venv/bin/pip install torch==2.14.0 torchvision==0.29.2 --quiet"
        else
            print_and_log "Installing CPU-only version of torch==2.14.0..."
            run_cmd ".venv/bin/pip install torch==2.14.0 torchvision==0.29.2 --index-url https://download.pytorch.org/whl/cpu --quiet"
        fi
    fi
else
    print_and_log "Skipping PyTorch installation."
fi

print_and_log "Fetching Kraken models..."

#run_cmd ".venv/bin/kraken list"
print_and_log "Downloading Tridis_Medieval_EarlyModern.mlmodel..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.10788591"

print_and_log "Downloading cremma-generic-1.0.1.mlmodel..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.7631619"

print_and_log "Downloading ManuMcFondue.mlmodel..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.10886224"

print_and_log "Downloading catmus-medieval.mlmodel..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.12743230"

print_and_log "Downloading CATMUS Print Model (catmus-print-fondue-large.mlmodel)..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.10592716"

print_and_log "Downloading McCATMuS_nfd_nofix_V1.mlmodel..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.13788177"

print_and_log "Downloading LECTAUREP Contemporary French (lectaurep_base.mlmodel)..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.6542744"

print_and_log "Downloading Lucien Peraire's handwriting (peraire2_ft_MMCFR.mlmodel)..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.8193498"

print_and_log "Downloading German Handwriting (german_handwriting.mlmodel)..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.7933463"

print_and_log "Downloading Modern English Print Model (en_best.mlmodel)..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.2577813"


print_and_log "Downloading and installing Kraken model (blla.mlmodel)..."
mkdir -p models
curl -L -o models/blla.mlmodel https://github.com/mittagessen/kraken/raw/refs/heads/main/kraken/blla.mlmodel

print_and_log "Downloading Party models (this may take a while)..."
mkdir -p models/party
print_and_log "Downloading Party Multilingual (model.safetensors)..."
curl -L -o models/party/party_multilingual_v3.safetensors https://zenodo.org/records/15075344/files/model.safetensors?download=1

print_and_log "Downloading Party European Languages (party_european_langs.safetensors)..."
curl -L -o models/party/party_european_langs.safetensors https://zenodo.org/records/15764161/files/party_european_langs.safetensors?download=1

read -p "Do you want to run the Kraken server now? (y/n): " server_choice

if [[ "$server_choice" == "y" || "$server_choice" == "Y" ]]; then
    print_and_log "Running the server..."
    print_and_log "To run the server later, use the following command:"
    print_and_log "    ./run_server.sh"
    run_cmd "./run_server.sh"
    print_and_log "Server is running in the background."
else
    print_and_log "To run the server later, use the following command:"
    print_and_log "    ./run_server.sh"
fi

print_and_log "Installation completed."
print_and_log "All output is logged in $LOGFILE."