import apiClient from './client'
import { SettingsResponse, SettingsUpdate } from '@/lib/types/api'

export const settingsApi = {
  get: async () => {
    const response = await apiClient.get<SettingsResponse>('/settings')
    return response.data
  },

  update: async (data: SettingsUpdate) => {
    const response = await apiClient.put<SettingsResponse>('/settings', data)
    return response.data
  }
}