import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import { fetchResumeStatus, fetchParsedResume, fetchResumeSkills, fetchResumeRoles, fetchResumeExperience, fetchResumeEducation, fetchResumeHealth, uploadResume, updateResumeStructured, reparseResume } from "@/api/resume"

export function useResumeStatus() {
  return useQuery({ queryKey: ["resumeStatus"], queryFn: fetchResumeStatus })
}

export function useParsedResume() {
  return useQuery({ queryKey: ["parsedResume"], queryFn: fetchParsedResume })
}

export function useResumeSkills() {
  return useQuery({ queryKey: ["resumeSkills"], queryFn: fetchResumeSkills })
}

export function useResumeRoles() {
  return useQuery({ queryKey: ["resumeRoles"], queryFn: fetchResumeRoles })
}

export function useResumeExperience() {
  return useQuery({ queryKey: ["resumeExperience"], queryFn: fetchResumeExperience })
}

export function useResumeEducation() {
  return useQuery({ queryKey: ["resumeEducation"], queryFn: fetchResumeEducation })
}

export function useResumeHealth() {
  return useQuery({ queryKey: ["resumeHealth"], queryFn: fetchResumeHealth })
}

const RESUME_QUERY_KEYS = ["resumeStatus", "parsedResume", "resumeSkills", "resumeRoles", "resumeExperience", "resumeEducation", "resumeHealth", "analytics"] as const

export function useSaveResume() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ version, parsed_json }: { version: number; parsed_json: Record<string, unknown> }) =>
      updateResumeStructured(version, parsed_json),
    onSuccess: () => {
      for (const key of RESUME_QUERY_KEYS) {
        queryClient.invalidateQueries({ queryKey: [key] })
      }
    },
  })
}

export function useUploadResume() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: uploadResume,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["resumeStatus"] })
      queryClient.invalidateQueries({ queryKey: ["parsedResume"] })
      queryClient.invalidateQueries({ queryKey: ["resumeSkills"] })
      queryClient.invalidateQueries({ queryKey: ["resumeRoles"] })
      queryClient.invalidateQueries({ queryKey: ["analytics"] })
    },
  })
}

export function useReparseResume() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: reparseResume,
    onSuccess: () => {
      for (const k of ["resumeStatus", "parsedResume", "resumeSkills", "resumeRoles", "resumeExperience", "resumeEducation", "resumeHealth", "analytics"]) {
        queryClient.invalidateQueries({ queryKey: [k] })
      }
    },
  })
}
