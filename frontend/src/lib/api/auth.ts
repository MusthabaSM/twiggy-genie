import type {
  AuthResponse,
  LoginRequest,
  LogoutResponse,
  ProfileResponse,
  ProfileUpdateRequest,
  SignupRequest,
} from '../../types/api';
import { apiRequest } from './client';

export function signupApi(payload: SignupRequest, signal?: AbortSignal): Promise<AuthResponse> {
  return apiRequest<AuthResponse>('/api/auth/signup', {
    method: 'POST',
    body: payload,
    signal,
  });
}

export function loginApi(payload: LoginRequest, signal?: AbortSignal): Promise<AuthResponse> {
  return apiRequest<AuthResponse>('/api/auth/login', {
    method: 'POST',
    body: payload,
    signal,
  });
}

export function logoutApi(token: string, signal?: AbortSignal): Promise<LogoutResponse> {
  return apiRequest<LogoutResponse>('/api/auth/logout', {
    method: 'POST',
    token,
    signal,
  });
}

export function getProfileApi(token: string, signal?: AbortSignal): Promise<ProfileResponse> {
  return apiRequest<ProfileResponse>('/api/profile', {
    method: 'GET',
    token,
    signal,
  });
}

export function updateProfileApi(
  token: string,
  payload: ProfileUpdateRequest,
  signal?: AbortSignal,
): Promise<ProfileResponse> {
  return apiRequest<ProfileResponse>('/api/profile', {
    method: 'PATCH',
    token,
    body: payload,
    signal,
  });
}
