"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import {
  fetchContinuousGenerationJob,
  fetchCurrentContinuousGeneration,
  startContinuousGeneration,
  stopContinuousGeneration,
  type ContinuousGenerationJobResponse,
  type VolumeWorkflowResponse,
} from "../../lib/api";

export type ContinuousCount = 2 | 5 | 10 | 20;
type ContinuousAction = "start" | "stop" | null;

type UseContinuousGenerationOptions = {
  enabled: boolean;
  projectId: string;
  encodedProjectId: string;
  nextChapterNumber: number;
  nextChapterNeedsOutline: boolean;
  volumeWorkflowStatus?: VolumeWorkflowResponse["status"];
  busy: boolean;
  preserveCandidateView: boolean;
  refresh: (options?: { invalidateChapter?: boolean }) => Promise<unknown>;
};

export function useContinuousGeneration({
  enabled,
  projectId,
  encodedProjectId,
  nextChapterNumber,
  nextChapterNeedsOutline,
  volumeWorkflowStatus,
  busy,
  preserveCandidateView,
  refresh,
}: UseContinuousGenerationOptions) {
  const router = useRouter();
  const [count, setCount] = useState<ContinuousCount>(5);
  const [job, setJob] = useState<ContinuousGenerationJobResponse | null>(null);
  const [error, setError] = useState("");
  const [action, setAction] = useState<ContinuousAction>(null);
  const active = job?.status === "queued" || job?.status === "running" || job?.status === "stopping";
  const preserveReading = useRef(preserveCandidateView);

  useEffect(() => {
    preserveReading.current = preserveCandidateView;
  }, [preserveCandidateView]);

  useEffect(() => {
    let cancelled = false;
    if (!enabled || !projectId) {
      setJob(null);
      return;
    }
    fetchCurrentContinuousGeneration(projectId)
      .then((current) => {
        if (cancelled) return;
        setJob(current);
        if (!current || preserveReading.current) return;
        const lastChapter = current.completed_chapters.at(-1);
        if (current.status === "completed" && lastChapter) {
          router.replace(`/projects/${encodedProjectId}/write?chapter=${lastChapter}`);
        } else if (current.status === "stopped") {
          openStoppedJobDestination(current);
        }
      })
      .catch(() => {
        if (!cancelled) setJob(null);
      });
    return () => {
      cancelled = true;
    };
  }, [enabled, projectId]);

  useEffect(() => {
    if (!enabled || !projectId || !job?.job_id || !active) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      fetchContinuousGenerationJob(projectId, job.job_id)
        .then(async (current) => {
          if (cancelled) return;
          setJob(current);
          if (current.status !== "completed" && current.status !== "stopped" && current.status !== "failed") {
            return;
          }
          await refresh({ invalidateChapter: false });
          if (cancelled || preserveReading.current) return;
          const lastChapter = current.completed_chapters.at(-1);
          if (current.status === "completed" && lastChapter) {
            router.replace(`/projects/${encodedProjectId}/write?chapter=${lastChapter}`);
          } else if (current.status === "stopped") {
            openStoppedJobDestination(current);
          }
        })
        .catch((reason) => {
          if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
        });
    }, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [active, encodedProjectId, enabled, job?.job_id, projectId, refresh, router]);

  function openRequiredOutline() {
    const needsVolume = volumeWorkflowStatus === "volume_missing";
    router.push(
      `/projects/${encodedProjectId}/outline?tab=${needsVolume ? "arcs" : "chapters"}&chapter=${nextChapterNumber}&reason=${needsVolume ? "volume_missing" : "volume_detail_required"}`,
    );
  }

  function openStoppedJobDestination(current: ContinuousGenerationJobResponse) {
    if (current.stop_reason === "next_volume_required") {
      router.replace(
        `/projects/${encodedProjectId}/outline?tab=arcs&chapter=${current.current_chapter}&reason=volume_missing`,
      );
      return;
    }
    if (current.stop_reason === "volume_detail_required") {
      router.replace(
        `/projects/${encodedProjectId}/outline?tab=chapters&chapter=${current.current_chapter}&reason=volume_detail_required`,
      );
      return;
    }
    if (["candidate_confirmation_required", "candidate_length_revision_required"].includes(current.stop_reason) && current.current_chapter > 0) {
      router.replace(`/projects/${encodedProjectId}/write?chapter=${current.current_chapter}`);
    }
  }

  async function start() {
    if (!enabled || busy || active || action) return;
    if (nextChapterNeedsOutline) {
      openRequiredOutline();
      return;
    }
    setAction("start");
    setError("");
    try {
      setJob(await startContinuousGeneration(projectId, count));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setAction(null);
    }
  }

  async function stop() {
    if (!job?.job_id || !active || action) return;
    setAction("stop");
    setError("");
    try {
      setJob(await stopContinuousGeneration(projectId, job.job_id));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setAction(null);
    }
  }

  return {
    action,
    active,
    count,
    error,
    job,
    setCount,
    start,
    stop,
  };
}
