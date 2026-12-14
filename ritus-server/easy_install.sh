#!/bin/bash

# Logfile
LOGFILE="install.log"
touch $LOGFILE

# Helper function to print and log messages
print_and_log() {
    echo -e "$1"
    echo -e "$1" >> $LOGFILE
}

# Function to run a command and log output
run_cmd() {
    print_and_log "Running: $1"
    eval "$1" >> $LOGFILE 2>&1
    if [[ $? -ne 0 ]]; then
        print_and_log "ERROR: Command '$1' failed. Check $LOGFILE for details."
        exit 1
    fi
}

print_and_log "Installation script started."

# Check for Python and ensurepip
print_and_log "Ensuring Python package manager is installed..."
run_cmd "python -m ensurepip --upgrade"

# 2. NumPy: kraken==7.3 needs numpy<2.5 and opencv-python 4.12 needs <2.3;
# validated as numpy==2.2.6 alongside kraken 7.3/torch 2.14.0.
print_and_log "Installing numpy..."
run_cmd "pip install numpy==2.2.6"

print_and_log "Installing sqllite..."
run_cmd "pip install flask_sqlalchemy"

print_and_log "Installing backports.tarfile==1.2"
run_cmd "pip install backports.tarfile==1.2"

# Install Kraken and its required dependencies.
# kraken is installed with --no-deps so that no later step can move it to
# another version: that has happened twice (5.2.7 -> 6.0.3, then 6.0.3 ->
# 7.3, both pulled in by `pip install git+.../party.git`). Its own
# dependencies are listed explicitly below instead.
# kraken 7 is required: user fine-tuned models in models/custom/ are kraken 7
# safetensors files, which kraken 6 cannot read.
print_and_log "Installing Kraken version 7.3..."
run_cmd "pip install kraken==7.3 --no-deps"

# Kraken 7.3's own dependencies (from its packaging metadata), pinned to the
# versions validated together. torch/torchvision are installed further below
# since the right build (CPU/CUDA/MPS) depends on the target machine.
print_and_log "Installing kraken dependencies..."
run_cmd "pip install click==8.2.1 jsonschema lxml requests regex pyarrow packaging protobuf jinja2==3.1.6 python-bidi==0.6.7 scipy==1.16.3 scikit-learn==1.7.2 scikit-image==0.26.0 shapely==2.1.2 threadpoolctl==3.6.0 coremltools==9.0 rich==14.0.0 lightning==2.6.6 torchmetrics==1.4.3 safetensors==0.7.0 htrmopo==0.6 iso639-lang platformdirs"
# Install server libraries
print_and_log "Installing Flask..."
run_cmd "pip install flask"

print_and_log "Installing Flask CORS..."
run_cmd "pip install flask_cors"

print_and_log "Installing Flask migrate and sqlalchemy..."
run_cmd "pip install flask-migrate flask-sqlalchemy"

print_and_log "Installing Pillow..."
run_cmd "pip install pillow"

print_and_log "Installing rapidfuzz..."
run_cmd "pip install rapidfuzz"

print_and_log "Installing opencv-python..."
run_cmd "pip install opencv-python==4.11.0.86"

print_and_log "Installing matplotlib..."
run_cmd "pip install matplotlib"

print_and_log "Installing pandas..."
run_cmd "pip install pandas"

# Party (git+https://github.com/mittagessen/party.git) is no longer
# installed: the server does not use it, and its current main branch needs
# htrmopo~=0.3, which conflicts with kraken 7.3 (htrmopo~=0.6).

print_and_log "Installing openai and httpx..."
run_cmd "pip install openai==1.55.3 httpx==0.27.2 --force-reinstall --quiet"

print_and_log "Installing anthropic and cryptography (Claude transcription, encrypted API keys)..."
run_cmd "pip install anthropic cryptography"

print_and_log "Installing flask_caching..."
run_cmd "pip install flask_caching"

print_and_log "Installing flask_jwt..."
run_cmd ".venv/bin/pip install flask_jwt --quiet"

print_and_log "Installing flask_jwt_extended ..."
run_cmd ".venv/bin/pip install flask_jwt_extended --quiet"

print_and_log "Installing transformers (TrOCR recognition models, e.g. TrOCR_Manicule_2026_Latin_Medieval)..."
# The TrOCR checkpoints are published in the transformers v5 layout
# (processor_config.json), which transformers 4.x cannot read - hence the
# >=5 floor. Without this package the server still starts and every kraken
# model works; only the TrOCR entries in the model dropdown fail.
# transformers 5.13+ needs safetensors>=0.8 and huggingface-hub 1.17+ needs
# click>=8.4; kraken 7.3 pins safetensors~=0.7 and click<8.3. Hence the pins.
run_cmd "pip install transformers==5.12.0 'huggingface-hub>=1.5,<1.17' --quiet"

# Check if user wants to install Torch for acceleration
read -p "Do you want to install PyTorch for GPU/CPU acceleration (this can take up to 10GB)? (y/n): " accel_choice

# kraken==7.3 requires torch>=2.9.0,<=2.14. torch==2.14.0/torchvision==0.29.2
# is what was validated with it. torchaudio is not used by the server and has
# no release for torch 2.10+, so it is not installed.
# The plain PyPI torch wheel for Linux already bundles CUDA; for an older
# driver, pick a matching index from https://pytorch.org/get-started/locally/
if [[ "$accel_choice" == "y" || "$accel_choice" == "Y" ]]; then
    if [[ "$(uname)" == "Darwin" ]]; then
        print_and_log "Installing torch==2.14.0 (MPS support on Apple Silicon)..."
        run_cmd "pip install torch==2.14.0 torchvision==0.29.2"
    else
        # For Linux, prompt the user to install CUDA or ROCm if applicable
        read -p "Do you have CUDA or ROCm installed? (y/n): " gpu_choice
        if [[ "$gpu_choice" == "y" || "$gpu_choice" == "Y" ]]; then
            print_and_log "Installing torch==2.14.0 with GPU support..."
            run_cmd "pip install torch==2.14.0 torchvision==0.29.2"
        else
            print_and_log "Installing CPU-only version of torch==2.14.0..."
            run_cmd "pip install torch==2.14.0 torchvision==0.29.2 --index-url https://download.pytorch.org/whl/cpu"
        fi
    fi
else
    print_and_log "Skipping PyTorch installation."
fi

# Optional: LayoutParser, used by "Enhanced multi column detection" to
# properly detect titles/columns/figures on complex manuscript pages. This
# is intentionally NOT run through run_cmd (which exits the whole install on
# failure) since it's an optional nice-to-have, not a hard dependency - if
# it fails to install or isn't installed at all, that feature just falls
# back to a built-in geometric heuristic that needs no extra packages.
read -p "Do you want to install optional LayoutParser support for better multi-column/title detection (uses the EfficientDet backend, no compiler needed)? (y/n): " layoutparser_choice
if [[ "$layoutparser_choice" == "y" || "$layoutparser_choice" == "Y" ]]; then
    print_and_log "Installing layoutparser[effdet]..."
    pip install "layoutparser[effdet]" >> "$LOGFILE" 2>&1
    if [[ $? -ne 0 ]]; then
        print_and_log "WARNING: layoutparser[effdet] failed to install. Enhanced multi column detection will still work using the built-in geometric fallback. See $LOGFILE for details."
    else
        print_and_log "layoutparser[effdet] installed. The PubLayNet model weights will download automatically the first time it's used."
    fi
else
    print_and_log "Skipping optional LayoutParser install."
fi

# Download and install models using Kraken
print_and_log "Fetching Kraken models..."

run_cmd "kraken list"
print_and_log "Downloading Tridis_Medieval_EarlyModern.mlmodel..."
run_cmd "kraken get 10.5281/zenodo.10788591"

print_and_log "Downloading cremma-generic-1.0.1.mlmodel..."
run_cmd "kraken get 10.5281/zenodo.7631619"

print_and_log "Downloading ManuMcFondue.mlmodel..."
run_cmd "kraken get 10.5281/zenodo.10886224"

print_and_log "Downloading catmus-medieval.mlmodel..."
run_cmd "kraken get 10.5281/zenodo.12743230"

print_and_log "Downloading CATMUS Print Model (catmus-print-fondue-large.mlmodel)..."
run_cmd "kraken get 10.5281/zenodo.10592716"

print_and_log "Downloading McCATMuS_nfd_nofix_V1.mlmodel..."
run_cmd "kraken get 10.5281/zenodo.13788177"

print_and_log "Downloading LECTAUREP Contemporary French (lectaurep_base.mlmodel)..."
run_cmd "kraken get 10.5281/zenodo.6542744"

print_and_log "Downloading Lucien Peraire's handwriting (peraire2_ft_MMCFR.mlmodel)..."
run_cmd "kraken get 10.5281/zenodo.8193498"

print_and_log "Downloading German Handwriting (german_handwriting.mlmodel)..."
run_cmd "kraken get 10.5281/zenodo.7933463"

print_and_log "Downloading Modern English Print Model (en_best.mlmodel)..."
run_cmd ".venv/bin/kraken get 10.5281/zenodo.2577813"

cp ~/.config/kraken/* ./models/

print_and_log "Downloading and installing Kraken model (blla.mlmodel)..."
mkdir -p models
curl -L -o models/blla.mlmodel https://github.com/mittagessen/kraken/raw/refs/heads/main/kraken/blla.mlmodel

print_and_log "Downloading Party models (this may take a while)..."
mkdir -p models/party
print_and_log "Downloading Party Multilingual (model.safetensors)..."
curl -L -o models/party/party_multilingual_v3.safetensors https://zenodo.org/records/15075344/files/model.safetensors?download=1

print_and_log "Downloading Party European Languages (party_european_langs.safetensors)..."
curl -L -o models/party/party_european_langs.safetensors https://zenodo.org/records/15764161/files/party_european_langs.safetensors?download=1

# Ask if the user wants to run the server now
read -p "Do you want to run the Kraken server now? (y/n): " server_choice

if [[ "$server_choice" == "y" || "$server_choice" == "Y" ]]; then
    print_and_log "Running the server..."
    print_and_log "To run the server later, use the following command:"
    print_and_log "    python krakenServer.py"
    
    python krakenServer.py
    print_and_log "Server is running in the background."
else
    print_and_log "To run the server later, use the following command:"
    print_and_log "    python krakenServer.py"
fi

print_and_log "Installation completed."
print_and_log "All output is logged in $LOGFILE."
