import { SERVER_URL } from "./config";
import { toaster } from "@/components/ui/toaster";

// Authentication utilities
export const getAuthToken = () => localStorage.getItem('authToken');
export const setAuthToken = (token) => localStorage.setItem('authToken', token);
export const removeAuthToken = () => localStorage.removeItem('authToken');
export const getCurrentUser = () => {
  const userStr = localStorage.getItem('currentUser');
  return userStr ? JSON.parse(userStr) : null;
};
export const setCurrentUser = (user) => localStorage.setItem('currentUser', JSON.stringify(user));
export const removeCurrentUser = () => localStorage.removeItem('currentUser');

const getAuthHeaders = () => {
  const token = getAuthToken();
  console.log('Auth token retrieved:', token ? token.substring(0, 50) + '...' : 'null');
  return token ? { 'Authorization': `Bearer ${token}` } : {};
};

const apiRequest = async (url, options = {}) => {
  const headers = {
    'Content-Type': 'application/json',
    ...getAuthHeaders(),
    ...options.headers,
  };

  // If body is FormData, let the browser set the Content-Type header
  if (options.body instanceof FormData) {
    delete headers['Content-Type'];
  }

  const response = await fetch(url, {
    ...options,
    headers,
  });

  if (response.status === 401) {
    // Token expired or invalid
    removeAuthToken();
    removeCurrentUser();
    window.location.href = '/login';
    throw new Error('Authentication required');
  }

  return response;
};

export const login = async (username, password) => {
  try {
    const response = await fetch(`${SERVER_URL}/api/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (!response.ok) throw new Error("Invalid credentials");
    const data = await response.json();
    // Note: Token and user storage is now handled by AuthContext
    return data;
  } catch (error) {
    toaster.create({
      title: "Login Failed",
      description: error.message || "Invalid credentials",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const logout = () => {
  // Note: Token and user removal is now handled by AuthContext
  window.location.href = '/login';
};

// withStats=false skips the per-project counts/models so the list returns
// at once; pair it with fetchProjectsStats().
export const fetchProjects = async (withStats = true) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects${withStats ? "" : "?stats=0"}`
    );
    if (!response.ok) throw new Error("Failed to fetch projects");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to fetch projects",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const fetchProjectsStats = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/stats`);
  if (!response.ok) throw new Error("Failed to fetch project statistics");
  return await response.json();
};

export const createProject = async (projectData) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/projects`, {
      method: "POST",
      body: JSON.stringify(projectData),
    });
    if (!response.ok) throw new Error("Failed to create project");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to create project",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const deleteProject = async (id) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/projects/${id}`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error("Failed to delete project");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to delete project",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const fetchProject = async (id) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/projects/${id}`);
    if (!response.ok) throw new Error("Failed to fetch project");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to fetch project",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const updateProject = async (id, data) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/projects/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    });
    if (!response.ok) throw new Error("Failed to update project");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to update project",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

// Batch runners (e.g. "Process Table" on the projects list) call some of the
// helpers below once per project and report progress themselves, so those take
// a `silent` option that suppresses the per-call toasts. Errors are still
// thrown; only the pop-ups are skipped.
export const fetchImages = async (projectId, { silent = false } = {}) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/images`
    );
    if (!response.ok) throw new Error("Failed to fetch images");
    return await response.json();
  } catch (error) {
    if (!silent) {
      toaster.create({
        title: "Error",
        description: error.message || "Failed to fetch images",
        type: "error",
        duration: 3000,
      });
    }
    throw error;
  }
};

export const uploadImages = async (projectId, formData, onProgress) => {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const token = getAuthToken();

    xhr.open("POST", `${SERVER_URL}/api/projects/${projectId}/upload`);

    if (token) {
      xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    }

    if (onProgress && xhr.upload) {
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) {
          const percentComplete = Math.round((event.loaded / event.total) * 100);
          onProgress(percentComplete);
        }
      };
    }

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const response = JSON.parse(xhr.responseText);
          resolve(response);
        } catch {
          reject(new Error("Invalid JSON response"));
        }
      } else {
        try {
          const errorData = JSON.parse(xhr.responseText);
          reject(new Error(errorData.message || "Upload failed"));
        } catch {
          reject(new Error("Upload failed"));
        }
      }
    };

    xhr.onerror = () => {
      reject(new Error("Network error occurred during upload"));
    };

    xhr.send(formData);
  }).catch((error) => {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to upload images",
      type: "error",
      duration: 3000,
    });
    throw error;
  });
};

export const deleteImage = async (imageId) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/images/${imageId}`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error("Failed to delete image");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to delete image",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const updateImage = async (imageId, data) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/images/${imageId}`, {
      method: "PUT",
      body: JSON.stringify(data),
    });
    if (!response.ok)
      throw new Error(`Failed to update image: ${response.status}`);
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to update image",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

// Dangerous on purpose: replaces the human transcription with the model's own
// output. The caller is expected to confirm with the user before calling this.
export const overwriteImageWithAuto = async (imageId) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/images/${imageId}/overwrite-with-auto`,
      { method: "POST" }
    );
    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      throw new Error(errorData.error || "Failed to overwrite transcription");
    }
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to overwrite transcription",
      type: "error",
      duration: 4000,
    });
    throw error;
  }
};

// Fetches whether this server is transcribing on GPU or CPU. Fixed for the
// lifetime of the server process, so callers can fetch it once and cache it.
export const fetchTranscribeDeviceStatus = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/transcribe/device-status`);
  if (!response.ok) throw new Error("Failed to fetch device status");
  return await response.json();
};

export const transcribeImage = async (imageId, modelName, ignoreEdges = true, addPageBreak = false, redThreshold = 5.0, enhancedMultiColumn = false, columnGapRatio = 0.045, autofixErrors = true, aiCorrect = false) => {
  try {
    const formData = new FormData();
    formData.append("modelName", modelName);
    formData.append("ignoreEdges", ignoreEdges);
    formData.append("addPageBreak", addPageBreak);
    formData.append("redThreshold", redThreshold);
    formData.append("enhancedMultiColumn", enhancedMultiColumn);
    formData.append("columnGapRatio", columnGapRatio);
    formData.append("autofixErrors", autofixErrors);
    formData.append("aiCorrect", aiCorrect);
    const response = await apiRequest(`${SERVER_URL}/api/transcribe/${imageId}`, {
      method: "POST",
      body: formData,
    });
    if (!response.ok) {
      const errorData = await response.json();
      throw new Error(errorData.message || "Transcription failed");
    }
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to transcribe image",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const fetchProjectContent = async (projectId, { silent = false } = {}) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/content`
    );
    if (!response.ok) throw new Error("Failed to fetch project content");
    return await response.json();
  } catch (error) {
    if (!silent) {
      toaster.create({
        title: "Error",
        description: error.message || "Failed to fetch project content",
        type: "error",
        duration: 3000,
      });
    }
    throw error;
  }
};

/*
export const saveProjectContent = async (projectId, contentRows) => {
  try {
    // First, fetch existing content to determine which rows to update or create
    const existingContent = await fetchProjectContent(projectId);
    const existingIds = new Set(existingContent.map((row) => row.id));

    // Separate rows into create and update operations
    const createRows = contentRows.filter(
      (row) => !row.id || !existingIds.has(row.id)
    );
    const updateRows = contentRows.filter(
      (row) => row.id && existingIds.has(row.id)
    );

    // Perform create operations
    for (const row of createRows) {
      const response = await fetch(
        `${SERVER_URL}/api/projects/${projectId}/content`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ data: row }),
        }
      );
      if (!response.ok) throw new Error("Failed to create content row");
    }

    // Perform update operations
    for (const row of updateRows) {
      const response = await fetch(
        `${SERVER_URL}/api/projects/${projectId}/content/${row.id}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ data: row }),
        }
      );
      if (!response.ok) throw new Error("Failed to update content row");
    }

    // Delete rows that are no longer in contentRows
    const currentIds = new Set(
      contentRows.map((row) => row.id).filter((id) => id)
    );
    const deleteIds = existingContent
      .filter((row) => !currentIds.has(row.id))
      .map((row) => row.id);
    for (const id of deleteIds) {
      const response = await fetch(
        `${SERVER_URL}/api/projects/${projectId}/content/${id}`,
        {
          method: "DELETE",
        }
      );
      if (!response.ok) throw new Error("Failed to delete content row");
    }

    toaster.create({
      title: "Success",
      description: "Project content saved successfully",
      type: "success",
      duration: 3000,
    });
    return { message: "Content saved" };
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to save project content",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};
*/
export const saveProjectContent = async (
  projectId,
  contentRows,
  { silent = false } = {}
) => {
  try {
    const existingContent = await fetchProjectContent(projectId, { silent });
    const payload = {
      delete: existingContent.map((row) => row.id),
      create: contentRows,
    };

    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/content/bulk`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );

    if (!response.ok)
      throw new Error("Failed to perform bulk content operations");

    if (!silent) {
      toaster.create({
        title: "Success",
        description: "Project content saved successfully",
        type: "success",
        duration: 3000,
      });
    }

    return { message: "Content saved" };
  } catch (error) {
    if (!silent) {
      toaster.create({
        title: "Error",
        description: error.message || "Failed to save project content",
        type: "error",
        duration: 3000,
      });
    }
    throw error;
  }
};

// matchingMethod: "ngram" (n-gram matcher, default) or "legacy" (legacy algorithm)
export const startBatchProcess = async (
  projectId,
  similarityThreshold,
  matchingMethod = "ngram",
  { silent = false } = {}
) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/batch-process`,
      {
        method: "POST",
        body: JSON.stringify({
          similarity_threshold: similarityThreshold * 100,
          method: matchingMethod,
        }),
      }
    );
    if (!response.ok) {
      const errorData = await response.json();
      throw new Error(errorData.error || "Failed to start batch process");
    }
    return await response.json();
  } catch (error) {
    if (!silent) {
      toaster.create({
        title: "Error",
        description: error.message || "Failed to start batch process",
        type: "error",
        duration: 3000,
      });
    }
    throw error;
  }
};

export const getBatchProcessStatus = async (projectId, { silent = false } = {}) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/batch-process`
    );
    if (!response.ok) {
      const errorData = await response.json();
      throw new Error(
        errorData.error || "Failed to fetch batch process status"
      );
    }
    return await response.json();
  } catch (error) {
    if (!silent) {
      toaster.create({
        title: "Error",
        description: error.message || "Failed to fetch batch process status",
        type: "error",
        duration: 3000,
      });
    }
    throw error;
  }
};

export const cancelBatchProcess = async (projectId) => {
  try {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/batch-process`,
      {
        method: "DELETE",
      }
    );
    if (!response.ok) {
      const errorData = await response.json();
      throw new Error(errorData.error || "Failed to cancel batch process");
    }
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to cancel batch process",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const aiAutoFix = async (question) => {
  try {
    console.log("fetch to ai send...");
    const response = await apiRequest(`${SERVER_URL}/api/ai-autofix`, {
      method: "POST",
      body: JSON.stringify({ question }),
    });

    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }

    const data = await response.json();

    console.log("ai data reveived:");
    console.log(data);

    if (data.error) {
      throw new Error(data.error);
    }

    return data.text;
  } catch (error) {
    toaster.create({
      title: "AI Auto Fix Error",
      description: error.message || "Failed to process AI auto fix",
      type: "error",
      duration: 5000,
    });
    throw error;
  }
};

// User management functions
export const fetchUsers = async () => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/users`);
    if (!response.ok) throw new Error("Failed to fetch users");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to fetch users",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const createUser = async (userData) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/users`, {
      method: "POST",
      body: JSON.stringify(userData),
    });
    if (!response.ok) throw new Error("Failed to create user");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to create user",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const updateUser = async (userId, userData) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/users/${userId}`, {
      method: "PUT",
      body: JSON.stringify(userData),
    });
    if (!response.ok) throw new Error("Failed to update user");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to update user",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const deleteUser = async (userId) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/users/${userId}`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error("Failed to delete user");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to delete user",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const shareProject = async (userId, projectId) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/users/${userId}/projects/${projectId}/share`, {
      method: "POST",
    });
    if (!response.ok) throw new Error("Failed to share project");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to share project",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const unshareProject = async (userId, projectId) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/users/${userId}/projects/${projectId}/unshare`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error("Failed to unshare project");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to unshare project",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

export const updateProjectShares = async (projectId, userIds) => {
  try {
    const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/shares`, {
      method: "POST",
      body: JSON.stringify({ user_ids: userIds }),
    });
    if (!response.ok) throw new Error("Failed to update project shares");
    return await response.json();
  } catch (error) {
    toaster.create({
      title: "Error",
      description: error.message || "Failed to update project shares",
      type: "error",
      duration: 3000,
    });
    throw error;
  }
};

// ---------------------------------------------------------------------------
// IIIF server-side background download
// ---------------------------------------------------------------------------

/**
 * Start (or resume) a server-side IIIF download.
 * @param {number} projectId
 * @param {string|null} confirm  null | "append" | "restart"
 * @returns {Promise<{message, start_page}|{conflict, image_count, message}>}
 */
export const startIiifDownload = async (projectId, confirm = null) => {
  const body = confirm ? { confirm } : {};
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/iiif-download`,
    { method: "POST", body: JSON.stringify(body) }
  );
  const data = await response.json();
  if (!response.ok && response.status !== 409) {
    throw new Error(data.error || "Failed to start IIIF download");
  }
  return { status: response.status, data };
};

/**
 * Give a project a plain list of page-image URLs to download (Cantus import).
 * The download itself is then started with startIiifDownload.
 * @param {number} projectId
 * @param {{label: string, url: string}[]} pages
 */
export const setProjectPageList = async (projectId, pages) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/page-list`,
    { method: "PUT", body: JSON.stringify({ pages }) }
  );
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Failed to save the page list");
  return data;
};

/**
 * Append table rows to a project (no deleting), in chunks.
 * @param {number} projectId
 * @param {object[]} rows
 */
export const appendProjectContent = async (projectId, rows, chunkSize = 1000) => {
  for (let i = 0; i < rows.length; i += chunkSize) {
    const response = await apiRequest(
      `${SERVER_URL}/api/projects/${projectId}/content/bulk`,
      { method: "POST", body: JSON.stringify({ create: rows.slice(i, i + chunkSize) }) }
    );
    if (!response.ok) throw new Error("Failed to save table rows");
  }
};

/**
 * Get current IIIF download job status for a project.
 * @param {number} projectId
 * @returns {Promise<{status, current_page, total_pages, start_page, error_message}>}
 */
export const getIiifDownloadStatus = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/iiif-download`
  );
  if (!response.ok) throw new Error("Failed to get IIIF download status");
  return await response.json();
};

/**
 * Cancel a running IIIF download.
 * @param {number} projectId
 */
export const cancelIiifDownload = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/iiif-download`,
    { method: "DELETE" }
  );
  if (!response.ok) throw new Error("Failed to cancel IIIF download");
  return await response.json();
};

/**
 * Fully delete the IIIF download job record from the DB (e.g. after Delete All Images).
 * @param {number} projectId
 */
export const resetIiifJob = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/iiif-download?reset=true`,
    { method: "DELETE" }
  );
  // Ignore 404 – no job to delete is fine
  if (!response.ok && response.status !== 404) throw new Error("Failed to reset IIIF job");
  return response.status === 404 ? {} : await response.json();
};


// ---------------------------------------------------------------------------
// Batch transcription (server-side background)
// ---------------------------------------------------------------------------

/**
 * Start a server-side batch transcription job.
 * @param {number} projectId
 * @param {string} modelName
 * @param {"skip"|"continue"|"override"|"range"} mode
 * @param {boolean} ignoreEdges
 * @param {number|null} rangeFrom
 * @param {number|null} rangeTo
 * @param {boolean} addPageBreak
 * @param {number} redThreshold
 * @param {boolean} enhancedMultiColumn
 * @param {number} columnGapRatio
 * @param {boolean} autofixErrors
 * @param {boolean} aiCorrect
 */
export const startBatchTranscribe = async (
  projectId,
  modelName,
  mode = "skip",
  ignoreEdges = true,
  rangeFrom = null,
  rangeTo = null,
  addPageBreak = false,
  redThreshold = 5.0,
  enhancedMultiColumn = false,
  columnGapRatio = 0.045,
  autofixErrors = true,
  aiCorrect = false,
  redAuto = false
) => {
  const payload = { red_auto: redAuto, model_name: modelName, mode, ignore_edges: ignoreEdges, add_page_break: addPageBreak, red_threshold: redThreshold, enhanced_multi_column: enhancedMultiColumn, column_gap_ratio: columnGapRatio, autofix_errors: autofixErrors, ai_correct: aiCorrect };
  if (mode === "range") {
    payload.range_from = rangeFrom;
    payload.range_to = rangeTo;
  }
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/batch-transcribe`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to start transcription");
  return data;
};

/**
 * Get current batch transcription job status.
 * @param {number} projectId
 */
export const getBatchTranscribeStatus = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/batch-transcribe`
  );
  if (!response.ok) throw new Error("Failed to get transcription status");
  return await response.json();
};

/**
 * Request cancellation of a running batch transcription job.
 * @param {number} projectId
 */
export const cancelBatchTranscribe = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/batch-transcribe`,
    { method: "DELETE" }
  );
  if (!response.ok) throw new Error("Failed to cancel transcription");
  return await response.json();
};

/**
 * Blank the human (main) transcription of every image in a project.
 * The model's own output (auto_transcribed_text) is left untouched.
 * Dangerous on purpose - callers should confirm with the user first.
 * @param {number} projectId
 */
export const clearProjectTranscriptions = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/clear-transcriptions`,
    { method: "POST" }
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to clear transcriptions");
  return data;
};


// ---------------------------------------------------------------------------
// Bulk job control ("all projects")
// ---------------------------------------------------------------------------

/**
 * Start transcription for every owned project in a single request.
 *
 * One call instead of one POST per project: the server decides which projects
 * to include and reports back what it started and what it skipped, so a
 * partial failure is readable instead of a silent no-op.
 *
 * @param {object} options - same option names as startBatchTranscribe, plus
 *   includeCompleted to re-transcribe projects that are already finished.
 * @returns {Promise<{started: Array<{id,name}>, skipped: Array<{id,name,reason}>}>}
 */
export const startBatchTranscribeAll = async ({
  modelName,
  mode = "skip",
  ignoreEdges = true,
  addPageBreak = false,
  redThreshold = 5.0,
  enhancedMultiColumn = false,
  columnGapRatio = 0.045,
  autofixErrors = true,
  aiCorrect = false,
  includeCompleted = false,
  redAuto = false,
  projectIds = null,
  // With modelName "auto": {reference_model, models, fallback_model, reevaluate}
  autoEval = null,
}) => {
  const response = await apiRequest(`${SERVER_URL}/api/batch-transcribe/all`, {
    method: "POST",
    body: JSON.stringify({
      model_name: modelName,
      mode,
      ignore_edges: ignoreEdges,
      add_page_break: addPageBreak,
      red_threshold: redThreshold,
      red_auto: redAuto,
      enhanced_multi_column: enhancedMultiColumn,
      column_gap_ratio: columnGapRatio,
      autofix_errors: autofixErrors,
      ai_correct: aiCorrect,
      include_completed: includeCompleted,
      ...(autoEval ? { auto_eval: autoEval } : {}),
      // null = every owned project; a list scopes the run (Transcribe Selected).
      ...(projectIds ? { project_ids: projectIds } : {}),
    }),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to start transcriptions");
  return data;
};

/**
 * Stop every running/queued transcription job the user can see.
 * @returns {Promise<{cancelled: number[], count: number}>}
 */
export const cancelBatchTranscribeAll = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/batch-transcribe/all`, {
    method: "DELETE",
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to stop transcriptions");
  return data;
};

/**
 * Stop every running/queued IIIF download the user can see.
 * @returns {Promise<{cancelled: number[], count: number}>}
 */
export const cancelIiifDownloadAll = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/iiif-download/all`, {
    method: "DELETE",
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to stop downloads");
  return data;
};

/**
 * Admin-only dump of every background job row next to what the server process
 * is really running. Used by the Stuck Jobs diagnostics panel.
 */
export const fetchJobDiagnostics = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/jobs/diagnostics`);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to load job diagnostics");
  return data;
};


// ---------------------------------------------------------------------------
// Export transcriptions
// ---------------------------------------------------------------------------

/**
 * Trigger a CSV download of all transcribed images across owned/shared projects.
 */
/** Fetch a CSV export endpoint and hand the file to the browser. */
const downloadCsv = async (path, filename, errorMessage) => {
  const response = await apiRequest(`${SERVER_URL}${path}`);
  if (!response.ok) throw new Error(errorMessage);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
};

/** Every transcribed page of every accessible project, as one CSV. */
export const exportTranscriptions = async () =>
  downloadCsv(
    "/api/export/transcriptions",
    "transcriptions.csv",
    "Failed to export transcriptions"
  );

/** The data tables saved on the server for every accessible project. */
export const exportProjectTables = async () =>
  downloadCsv(
    "/api/export/tables",
    "project_tables.csv",
    "Failed to export project tables"
  );


// ---------------------------------------------------------------------------
// Domain config (admin-only)
// ---------------------------------------------------------------------------

/** Fetch the domain_config.json as a JSON object. */
export const getDomainConfig = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/domain-config`);
  if (!response.ok) throw new Error("Failed to fetch domain config");
  return await response.json();
};

/** Save the domain config object to domain_config.json. */
export const saveDomainConfig = async (config) => {
  const response = await apiRequest(`${SERVER_URL}/api/domain-config`, {
    method: "PUT",
    body: JSON.stringify(config),
  });
  if (!response.ok) throw new Error("Failed to save domain config");
  return await response.json();
};

/** Models found on the server beyond the built-in list: {custom: [{id, label}]}. */
export const fetchAvailableModels = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/models`);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Could not load the model list");
  return data;
};

/* ------------------------------------------------------------------ *
 * Claude API key, sharing and usage (per user)
 * ------------------------------------------------------------------ */

const claudeRequest = async (path, options = {}) => {
  const response = await apiRequest(`${SERVER_URL}/api/claude/${path}`, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Claude settings request failed");
  return data;
};

/** Own key (masked), who it is shared with, the key in use, its usage (24h and total) and estimated credit. */
export const getClaudeSettings = () => claudeRequest("settings");

/** Store (and validate) the caller's Anthropic API key. */
export const setClaudeKey = (apiKey) =>
  claudeRequest("key", { method: "PUT", body: JSON.stringify({ api_key: apiKey }) });

export const deleteClaudeKey = () => claudeRequest("key", { method: "DELETE" });

/** Clear the usage log of the caller's own key; the credit estimate is kept. */
export const resetClaudeUsage = () => claudeRequest("usage", { method: "DELETE" });

/** Who may transcribe with the caller's key: everyone, or the listed user ids. */
export const setClaudeSharing = (shareWithAll, userIds) =>
  claudeRequest("sharing", {
    method: "PUT",
    body: JSON.stringify({ share_with_all: shareWithAll, user_ids: userIds }),
  });

/** The balance the Anthropic Console shows now (USD); null clears it. */
export const setClaudeCredit = (balanceUsd) =>
  claudeRequest("credit", { method: "PUT", body: JSON.stringify({ balance_usd: balanceUsd }) });

/* ------------------------------------------------------------------ *
 * eCatalogus dictionaries (admin)
 * ------------------------------------------------------------------ */

/** What is cached right now: per-vocabulary row counts and when it was pulled. */
export const fetchDictionaryStatus = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/admin/dictionaries`);
  if (!response.ok) throw new Error("Failed to read the dictionary status");
  return await response.json();
};

/**
 * Re-pull the controlled vocabularies from eCatalogus and carry any new terms
 * into ritus's own dictionaries. Slow by nature - the vocabularies are ~9 MB -
 * so the caller needs a generous timeout and a progress indicator.
 */
export const refreshDictionaries = async ({ source, dryRun = false } = {}) => {
  const response = await apiRequest(`${SERVER_URL}/api/admin/dictionaries/refresh`, {
    method: "POST",
    body: JSON.stringify({ source, dry_run: dryRun }),
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(payload?.error || "The dictionary refresh failed");
  }
  return payload;
};

/** Manual red level for a project (0-100), or null to return it to auto. */
export const setProjectRedSensitivity = async (projectId, sensitivity) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/red-sensitivity`,
    { method: "PUT", body: JSON.stringify({ sensitivity }) }
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to save red level");
  return data;
};

/**
 * Repair already-transcribed pages of several projects.
 * @param {object} options - projectIds, addPageBreak, removePageBreak, stripMarkup
 */
export const applyTextActions = async ({ projectIds, addPageBreak, removePageBreak, stripMarkup }) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/text-actions`, {
    method: "POST",
    body: JSON.stringify({
      project_ids: projectIds,
      add_page_break: addPageBreak,
      remove_page_break: removePageBreak,
      strip_markup: stripMarkup,
    }),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to apply text actions");
  return data;
};

/** Work out a project's red level from sample pages and save it on the project. */
export const calibrateProjectRedSensitivity = async (projectId) => {
  const response = await apiRequest(
    `${SERVER_URL}/api/projects/${projectId}/red-sensitivity/calibrate`,
    { method: "POST" }
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to determine the red level");
  return data;
};

/** Bulk AI autofix of transcribed text. No ids = all of the user's projects. */
export const startBulkAiAutofix = async (projectIds = []) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/ai-autofix`, {
    method: "POST",
    body: JSON.stringify({ project_ids: projectIds }),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Failed to start AI autofix");
  return data;
};

export const getBulkAiAutofixStatus = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/ai-autofix`);
  if (!response.ok) throw new Error("Failed to get AI autofix status");
  return await response.json();
};

export const cancelBulkAiAutofix = async () => {
  await apiRequest(`${SERVER_URL}/api/projects/ai-autofix`, { method: "DELETE" });
};

// --- Layout analysis & photogrammetry ---------------------------------------

const jsonOrThrow = async (response, fallback) => {
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(errorData.error || fallback);
  }
  return response.json();
};

// Runs the (non-AI) layout analysis of one image on the server and stores
// the result on the image. Returns {layout, px_per_mm, scale_source, ...}.
export const analyzeImageLayout = async (imageId) => {
  const response = await apiRequest(`${SERVER_URL}/api/images/${imageId}/layout`, { method: "POST" });
  return jsonOrThrow(response, "Layout analysis failed");
};

// The stored layout (layout is null when the image was never analysed).
export const fetchImageLayout = async (imageId) => {
  const response = await apiRequest(`${SERVER_URL}/api/images/${imageId}/layout`);
  return jsonOrThrow(response, "Failed to load the layout");
};

// Saved photogrammetry segments, or segments on the detected leaf edges.
export const fetchPhotogrammetry = async (imageId) => {
  const response = await apiRequest(`${SERVER_URL}/api/images/${imageId}/photogrammetry`);
  return jsonOrThrow(response, "Failed to load photogrammetry data");
};

// {phys_width_mm, phys_height_mm, px_per_mm, scale_source, segments, apply_to_project}
export const saveImageScale = async (imageId, data) => {
  const response = await apiRequest(`${SERVER_URL}/api/images/${imageId}/scale`, {
    method: "PUT",
    body: JSON.stringify(data),
  });
  return jsonOrThrow(response, "Failed to save the scale");
};

// --- Layout of a whole manuscript ------------------------------------------

// {rows, groups, job, pages, analyzed, stale, ...} - the table is computed by
// the server from the stored page analyses with the current scales.
export const fetchLayoutSummary = async (projectId) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/layout-summary`);
  return jsonOrThrow(response, "Failed to load the manuscript layout");
};

// Queue the analysis of every page of one manuscript (force: re-analyse
// pages that already have a current analysis).
export const startManuscriptLayout = async (projectId, force = false) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/layout-analysis`, {
    method: "POST",
    body: JSON.stringify({ force }),
  });
  return jsonOrThrow(response, "Failed to start the layout analysis");
};

export const cancelManuscriptLayout = async (projectId) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/layout-analysis`, { method: "DELETE" });
  return jsonOrThrow(response, "Failed to stop the layout analysis");
};

// Group the pages again from the stored analyses (no new analysis).
export const regroupManuscriptLayout = async (projectId) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/layout-summary/regroup`, { method: "POST" });
  return jsonOrThrow(response, "Failed to group the pages");
};

// Queue several manuscripts at once.
export const queueLayoutAnalysis = async (projectIds, force = false) => {
  const response = await apiRequest(`${SERVER_URL}/api/layout-analysis/queue`, {
    method: "POST",
    body: JSON.stringify({ project_ids: projectIds, force }),
  });
  return jsonOrThrow(response, "Failed to queue the layout analysis");
};

export const fetchLayoutQueue = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/layout-analysis/queue`);
  return jsonOrThrow(response, "Failed to load the layout queue");
};

// Download an authenticated server file (zip, png) under the server's name
// (Content-Disposition), or `fallbackName`.
export const downloadServerFile = async (path, fallbackName) => {
  const response = await apiRequest(`${SERVER_URL}${path}`);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(errorData.error || "Download failed");
  }
  const blob = await response.blob();
  const cd = response.headers.get("Content-Disposition") || "";
  const m = cd.match(/filename="?([^";]+)"?/);
  const name = m ? m[1] : fallbackName;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  return name;
};

// ---------------------------------------------------------------------------
// Automatic model selection (compare models on a sample page)
// ---------------------------------------------------------------------------

export const fetchModelEvaluation = async (projectId) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/model-evaluation`);
  return jsonOrThrow(response, "Failed to load the model comparison");
};

// Set the manuscript's sample page by hand.
export const setModelEvaluationPage = async (projectId, imageId) => {
  const response = await apiRequest(`${SERVER_URL}/api/projects/${projectId}/model-evaluation/sample-page`, {
    method: "PUT",
    body: JSON.stringify({ image_id: imageId }),
  });
  return jsonOrThrow(response, "Failed to set the sample page");
};

// body: {project_ids, reference_model, models, purpose: "evaluate"|"auto_transcribe",
//        repick_page, fresh_reference, reevaluate}
export const estimateModelEvaluation = async (body) => {
  const response = await apiRequest(`${SERVER_URL}/api/model-evaluation/estimate`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  return jsonOrThrow(response, "Failed to estimate the cost");
};

// body: {project_ids, reference_model, models, autofix, repick_page, fresh_reference, image_id}
export const queueModelEvaluation = async (body) => {
  const response = await apiRequest(`${SERVER_URL}/api/model-evaluation/queue`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  return jsonOrThrow(response, "Failed to start the model comparison");
};

export const cancelModelEvaluation = async (projectIds = null) => {
  const response = await apiRequest(`${SERVER_URL}/api/model-evaluation/queue`, {
    method: "DELETE",
    body: JSON.stringify(projectIds ? { project_ids: projectIds } : {}),
  });
  return jsonOrThrow(response, "Failed to cancel the model comparison");
};

export const fetchModelEvaluationQueue = async () => {
  const response = await apiRequest(`${SERVER_URL}/api/model-evaluation/queue`);
  return jsonOrThrow(response, "Failed to load the comparison queue");
};
