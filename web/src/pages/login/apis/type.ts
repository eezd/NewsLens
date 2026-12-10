export interface LoginRequestData {
  /** 用户名 */
  username: string
  /** 密码 */
  password: string
  /** 验证码 */
  code: string
  /** 一次性验证码标识 */
  captcha_id: string
}

export type CaptchaResponseData = ApiResponseData<{ captcha_id: string, image: string }>

export type LoginResponseData = ApiResponseData<{ token: string }>
